"""Focused stdlib tests for media normalization and Newznab search planning."""

import unittest

from nzb_search.search import (
    Release, deduplicate_releases, merge_releases, parse_media, plan_supplements,
    supplement_relevance,
)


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


class SupplementalSearchTests(unittest.TestCase):
    def setUp(self):
        self.anime = parse_media({
            "id": "tt5626028", "kind": "series", "titles": ["My Hero Academia", "Boku no Hero Academia"],
            "tvdbId": "305074", "season": 6, "episode": 1, "anime": True, "absoluteEpisode": 114,
        })
        self.baseline = {"t": "tvsearch", "tvdbid": "305074", "season": "6", "ep": "1", "extended": "1"}

    def release(self, title, *, guid="extra", **ids):
        return Release(1, "Fixture", guid, f"https://one/{guid}", title, 1234, **ids)

    def test_plans_german_season_and_absolute_text_before_id_fallback(self):
        queries = plan_supplements(self.anime, self.baseline)
        self.assertEqual([query.get("q") for query in queries[:4]], [
            "My Hero Academia S06 German", "My Hero Academia S06", "My Hero Academia S06E01",
            "My Hero Academia 114",
        ])
        self.assertEqual([query for query in queries if query["t"] == "tvsearch"], [
            {"t": "tvsearch", "tvdbid": "305074", "season": "6", "extended": "1"},
        ])
        self.assertNotIn(self.baseline, queries)
        text_baseline = {"t": "search", "q": "My.Hero.Academia S06", "extended": "1"}
        self.assertNotIn("My Hero Academia S06", [q.get("q") for q in plan_supplements(self.anime, text_baseline)])

    def test_uses_tvdb_coordinates_and_preserves_unicode_in_text_queries(self):
        media = parse_media({
            "id": "tvdb:42:2:7", "kind": "series", "titles": ["星の旅：序章"],
            "tvdbSeason": 2, "tvdbEpisode": 7, "anime": True, "absoluteEpisode": 19,
            "relativeAbsoluteEpisode": 8, "episodeAirDate": "2026-11-03",
        })
        baseline = {"t": "tvsearch", "tvdbid": "42", "season": "2026", "ep": "11/03"}
        queries = [query["q"] for query in plan_supplements(media, baseline)]
        self.assertEqual(queries[:4], ["星の旅 序章 2026 11 03", "星の旅 序章 S02 German", "星の旅 序章 S02", "星の旅 序章 S02E07"])
        self.assertIn("星の旅 序章 19", queries)
        self.assertIn("星の旅 序章 08", queries)

    def test_german_aliases_stay_high_in_the_plan(self):
        media = parse_media({
            "id": "tt1", "kind": "series", "season": 2, "episode": 3,
            "titles": ["Example Show", "Other Alias"], "germanTitles": ["Beispielserie", "Andere Serie"],
        })
        queries = [q.get("q") for q in plan_supplements(media, {"t": "tvsearch", "imdbid": "1"})[:8]]
        self.assertIn("Beispielserie S02", queries)
        self.assertIn("Andere Serie S02", queries)
        self.assertTrue(supplement_relevance(media, self.release("Beispielserie.S02.German.DL.1080p")))

    def test_same_season_absolute_and_german_pack_are_positive_evidence(self):
        releases = [
            self.release("My.Hero.Academia.S06E114.German.ML.1080p-WAREZCX", guid="absolute"),
            self.release("[ToonsHub] My Hero Academia (Dubs) - S06E114 (WEB 1080p x264 AAC)", guid="dub"),
            self.release("[Fansub] Boku no Hero Academia - 114v2 [1080p]", guid="fansub"),
            self.release("My.Hero.Academia.S06.German.DL.1080p", guid="pack"),
        ]
        for release in releases:
            with self.subTest(release=release.guid):
                self.assertGreater(supplement_relevance(self.anime, release), 0)
        combined = merge_releases(self.anime, [releases])
        self.assertEqual(set(combined), set(releases))
        self.assertEqual(combined[-1], releases[-1])

    def test_season_packs_keep_language_markers_after_the_season(self):
        titles = (
            "My.Hero.Academia.S06.German.ML.ANiME.1080p.WEB.H264-WAREZCX",
            "My.Hero.Academia.S06.German.ANIME.DL.AAC.720p.WebDL.h264-snk",
            "My.Hero.Academia.S06.2016.GERMAN.aac.1080p.WEB.h265-FritzBox",
        )
        for title in titles:
            with self.subTest(title=title):
                self.assertEqual(supplement_relevance(self.anime, self.release(title)), 2)

    def test_rejects_mismatched_title_or_numbering_even_with_a_matched_id(self):
        rejected = [
            "My.Hero.Academia.S05E114.1080p",
            "My.Hero.Academia.S06E02.1080p",
            "My.Hero.Academia.4th.E01.1080p-STARS",
            "[ASW] Boku no Hero Academia Memories - 114 [1080p]",
            "My.Hero.Academia.Vigilantes.S06E01.1080p",
            "Other.Show.S06E01.1080p",
            "My.Hero.Academia.1080p",
        ]
        for title in rejected:
            with self.subTest(title=title):
                self.assertEqual(supplement_relevance(self.anime, self.release(title, tvdb_id="305074")), 0)
        matching = "My.Hero.Academia.6th.E01.1080p"
        self.assertGreater(supplement_relevance(self.anime, self.release(matching)), 0)
        self.assertEqual(supplement_relevance(self.anime, self.release(matching, imdb_id="99", tvdb_id="305074")), 0)

        first_season = parse_media({
            "id": self.anime.id, "kind": "series", "titles": self.anime.titles,
            "season": 1, "episode": 1, "anime": True, "absoluteEpisode": 1,
        })
        self.assertTrue(supplement_relevance(first_season, self.release("My.Hero.Academia.S01E01.1080p")))
        self.assertFalse(supplement_relevance(first_season, self.release("My.Hero.Academia.2nd.E01.1080p")))
        self.assertFalse(supplement_relevance(first_season, self.release("[ASW] Boku no Hero Academia Memories - 01")))

    def test_caller_order_keeps_native_duplicate(self):
        baseline = self.release("My.Hero.Academia.S06E01.1080p", guid="native")
        supplemental = self.release("My.Hero.Academia.S06E01.1080p", guid="copy")
        self.assertEqual(deduplicate_releases([baseline, supplemental]), [baseline])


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
    def test_primary_movie_query_can_recover_release_filed_as_tv_hd(self):
        media = parse_media({
            "id": "tt15239678", "kind": "movie", "titles": ["Dune: Part Two"], "year": 2024,
        })
        release = Release(1, "Fixture", "tv-hd", "https://one/tv-hd", "Dune - Part Two (2024)", 14310276565)
        wrong_year = Release(1, "Fixture", "remake", "https://one/remake", "Dune.Part.Two.1984.1080p", 5000)
        feeds = {("Dune Part Two 2024", "2000,5040"): [release, wrong_year]}
        baseline = {"t": "movie", "imdbid": "15239678", "year": "2024"}
        queries = plan_supplements(media, baseline)
        self.assertEqual(queries[0], {"t": "search", "q": "Dune Part Two 2024", "cat": "2000,5040"})
        batches = (feeds.get((query.get("q"), query["cat"]), []) for query in queries)
        self.assertEqual(merge_releases(media, batches), [release])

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
        baseline = {"t": "tvsearch", "tvdbid": "371980", "season": "2", "ep": "3"}
        queries = plan_supplements(media, baseline)[:3]
        self.assertEqual(merge_releases(media, (feed.get(query.get("q"), []) for query in queries)),
                         [episode, pack])

    def test_severance_packs_with_repeated_season_or_release_tags(self):
        media = parse_media({
            "id": "tt11280740", "kind": "series", "titles": ["Severance"], "season": 2, "episode": 3,
        })
        titles = (
            "Severance.(2022).Season.2.S02.(2160p.ATVP.WEB-DL.x265.HEVC.10bit.DDP.5.1.Vyndros)",
            "Severance.S02.Hybrid.MULTI.2160p.WEB-DL.DV.HDR.H265-AOC",
            "Severance.S02.NORDiC.1080p.ATVP.WEB-DL.H.264-NORViNE",
        )
        for title in titles:
            with self.subTest(title=title):
                release = Release(1, "Fixture", "pack", "https://one/pack", title, 5000)
                self.assertEqual(supplement_relevance(media, release), 2)
        other = Release(1, "Fixture", "other", "https://one/other", "Severance.Season.2.S03.1080p", 5000)
        self.assertEqual(supplement_relevance(media, other), 0)

    def test_localized_film_and_absolute_anime_fill_missing_title_results(self):
        cases = [
            (
                {
                    "id": "tt1234", "kind": "movie", "titles": ["The Example", "Das Beispiel"],
                    "imdbId": "tt1234", "year": 2021,
                },
                {"t": "movie", "imdbid": "1234", "year": "2021"},
                "Das Beispiel 2021",
                "Das.Beispiel.2021.GERMAN.1080p-GROUP",
            ),
            (
                {
                    "id": "tt1234:2:3", "kind": "series", "titles": ["星の旅", "Star Journey"],
                    "imdbId": "tt1234", "season": 2, "episode": 3,
                    "anime": True, "absoluteEpisode": 15,
                },
                {"t": "tvsearch", "imdbid": "1234", "season": "2", "ep": "3"},
                "Star Journey 15",
                "[Fansub] Star Journey - 15v2 [1080p]",
            ),
        ]
        for value, baseline, extra, title in cases:
            with self.subTest(extra=extra):
                media = parse_media(value)
                queries = plan_supplements(media, baseline)[:7]
                release = Release(1, "Fixture", "guid", "https://one/grab", title, 1234)
                feed = {extra: [release]}
                self.assertIn(extra, [query.get("q") for query in queries])
                self.assertEqual(merge_releases(media, (feed.get(q.get("q"), [])
                                                       for q in queries)), [release])


if __name__ == "__main__":
    unittest.main()
