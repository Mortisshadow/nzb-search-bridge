"""Focused stdlib tests for media normalization and Newznab search planning."""

import unittest

from nzb_search.search import Release, merge_releases, parse_media, plan_queries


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
            "id": "tvdb:42:2:7", "kind": "series", "titles": ["Example: Show", "Alias"],
            "tvdbId": 42, "tvdbSeason": 2, "tvdbEpisode": 7,
        })
        queries = plan_queries(media)
        self.assertEqual(queries[0]["q"], "Example Show S02E07")
        self.assertEqual(queries[1]["q"], "Example Show S02")
        self.assertEqual(queries[2]["tvdbid"], "42")
        self.assertEqual((queries[2]["season"], queries[2]["ep"]), ("2", "7"))
        self.assertEqual((queries[3]["season"], "ep" in queries[3]), ("2", False))
        self.assertEqual(queries[4]["q"], "Alias S02E07")

    def test_movie_and_anime_query_variants(self):
        movie = parse_media({"id": "imdb:tt9", "kind": "movie", "titles": ["Example"], "year": 2021})
        self.assertTrue(any(q.get("t") == "movie" and q.get("imdbid") == "9" for q in plan_queries(movie)))
        self.assertTrue(any(q.get("q") == "Example 2021" for q in plan_queries(movie)))
        anime = parse_media({
            "id": "x", "kind": "series", "titles": ["星の旅：序章"], "season": 1,
            "episode": 3, "anime": True, "absoluteEpisode": 15, "relativeAbsoluteEpisode": 5,
            "episodeAirDate": "2026-11-03",
        })
        queries = [query["q"] for query in plan_queries(anime)]
        self.assertEqual(queries[:2], ["星の旅 序章 S01E03", "星の旅 序章 S01"])
        self.assertIn("星の旅 序章 2026 11 03", queries)
        self.assertIn("星の旅 序章 15", queries)
        self.assertIn("星の旅 序章 05", queries)
        self.assertIn("星の旅 序章 Season 1", queries)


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

    def test_episode_ranges_season_collection_and_repost(self):
        ranges = [
            self.release(guid="range", download_url="https://one/range",
                         title="Example.Show.S02E06-E08.1080p"),
            self.release(guid="pack", download_url="https://one/pack",
                         title="Example.Show.S01-S03.Complete"),
            self.release(guid="miss", download_url="https://one/miss",
                         title="Example.Show.S02E01-E06.1080p"),
        ]
        original = self.release(published="2026-03-29T12:00:00+00:00")
        repost = self.release(indexer_id=2, guid="repost", download_url="https://two/repost",
                              published="2026-04-04T12:00:00+00:00")
        merged = merge_releases(self.media, [ranges, [original, repost]])
        self.assertEqual({release.guid for release in merged}, {"range", "pack", "guid-1", "repost"})

    def test_wrong_date_and_wrong_imdb_are_filtered(self):
        media = parse_media({
            "id": "tt10:2:7", "kind": "series", "titles": ["Example Show"],
            "imdbId": "tt10", "season": 2, "episode": 7, "episodeAirDate": "2026-11-03",
        })
        today = self.release(guid="correct", title="Example.Show.2026.11.03.1080p")
        yesterday = self.release(guid="yesterday", title="Example.Show.2026.11.02.1080p")
        wrong_imdb = self.release(imdb_id="11")
        self.assertEqual(merge_releases(media, [[today, yesterday, wrong_imdb]]), [today])


class CoverageFixtures(unittest.TestCase):
    def test_dune_part_number_variant_recovers_german_release_without_media_id(self):
        media = parse_media({
            "id": "tt15239678", "kind": "movie", "titles": ["Dune: Part Two"], "year": 2024,
            "tmdbId": "693134",
        })
        queries = plan_queries(media)
        self.assertEqual([query["q"] for query in queries[:2]], ["Dune Part Two 2024", "Dune Part 2 2024"])
        self.assertEqual([query["cat"] for query in queries], ["2000,5040", "2000", "2000", "2000", "2000"])
        release = Release(1, "Fixture", "ldo", "https://one/ldo",
                          "Dune.Part.2.2024.GERMAN.720P.AC3.WEBRip.H265-LDO", 1234)
        other_part = Release(1, "Fixture", "other", "https://one/other",
                             "Dune.Part.20.2024.GERMAN.720p", 1234)
        feed = {"Dune Part 2 2024": [release, other_part]}
        self.assertEqual(merge_releases(media, (feed.get(query.get("q"), []) for query in queries[:2])),
                         [release])

    def test_primary_movie_query_can_recover_release_filed_as_tv_hd(self):
        media = parse_media({
            "id": "tt15239678", "kind": "movie", "titles": ["Dune: Part Two"], "year": 2024,
        })
        release = Release(1, "Fixture", "tv-hd", "https://one/tv-hd", "Dune - Part Two (2024)", 14310276565)
        feeds = {("Dune Part Two 2024", "2000,5040"): [release]}
        batches = (feeds.get((query.get("q"), query["cat"]), []) for query in plan_queries(media))
        self.assertEqual(merge_releases(media, batches), [release])

    def test_numeric_part_gets_spelled_out_movie_variant(self):
        media = parse_media({
            "id": "x", "kind": "movie", "titles": ["Série: Part 3"], "year": 2024,
        })
        self.assertEqual(plan_queries(media)[1]["q"], "Série Part Three 2024")
        release = Release(1, "Fixture", "guid", "https://one/grab", "Serie.Part.Three.2024.1080p", 1234)
        self.assertEqual(merge_releases(media, [[release]]), [release])

    def test_severance_primary_text_queries_keep_episode_and_season_releases(self):
        media = parse_media({
            "id": "tt11280740:2:3", "kind": "series", "titles": ["Severance"],
            "season": 2, "episode": 3, "tmdbId": "95396", "tvdbId": "371980",
        })
        episode = Release(1, "Fixture", "ethel", "https://one/ethel",
                          "Severance.S02E03.1080p.WEB.h264-ETHEL", 1000)
        pack = Release(1, "Fixture", "zerotwo", "https://one/zerotwo",
                       "Severance.2022.S02.German.DL.Atmos.1080p.ATVP.WEB.H264-ZeroTwo", 5000)
        feed = {"Severance S02E03": [episode], "Severance S02": [pack]}
        queries = plan_queries(media)[:2]
        self.assertEqual(merge_releases(media, (feed.get(query.get("q"), []) for query in queries)),
                         [episode, pack])

    def test_localized_film_and_absolute_anime_fill_missing_title_results(self):
        cases = [
            (
                {
                    "id": "tt1234", "kind": "movie", "titles": ["The Example", "Das Beispiel"],
                    "imdbId": "tt1234", "year": 2021,
                },
                "The Example 2021",
                "Das Beispiel 2021",
                "Das.Beispiel.2021.GERMAN.1080p-GROUP",
            ),
            (
                {
                    "id": "tt1234:2:3", "kind": "series", "titles": ["星の旅", "Star Journey"],
                    "imdbId": "tt1234", "season": 2, "episode": 3,
                    "anime": True, "absoluteEpisode": 15,
                },
                "星の旅 S02E03",
                "Star Journey 15",
                "[Fansub] Star Journey - 15v2 [1080p]",
            ),
        ]
        for value, baseline, extra, title in cases:
            with self.subTest(extra=extra):
                media = parse_media(value)
                queries = plan_queries(media)[:8]
                release = Release(1, "Fixture", "guid", "https://one/grab", title, 1234)
                feed = {baseline: [], extra: [release]}
                self.assertIn(baseline, [query.get("q") for query in queries])
                self.assertEqual(merge_releases(media, [feed[baseline]]), [])
                self.assertEqual(merge_releases(media, (feed.get(q.get("q"), [])
                                                       for q in queries)), [release])


if __name__ == "__main__":
    unittest.main()
