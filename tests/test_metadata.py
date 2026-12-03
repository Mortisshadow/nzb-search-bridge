import io
import json
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from nzb_search.metadata import MetadataError, MetadataResolver


class MetadataTests(unittest.TestCase):
    def setUp(self):
        patcher = patch("nzb_search.metadata.urlopen")
        self.addCleanup(patcher.stop)
        self.urlopen = patcher.start()
        self.resolver = MetadataResolver("https://cinemeta.test", tmdb_url="https://tmdb.test/3")

    def responses(self, *answers):
        self.urlopen.side_effect = [
            answer if isinstance(answer, Exception) else io.BytesIO(json.dumps(answer).encode())
            for answer in answers
        ]

    def requests(self):
        return [call.args[0] for call in self.urlopen.call_args_list]

    def test_numeric_imdb_movie_uses_keyless_lookup_and_connected_id(self):
        self.responses({"meta": {
            "id": "tt0111161", "type": "movie", "name": "The Shawshank Redemption",
            "releaseInfo": "1994", "moviedb_id": 278,
        }})
        movie = self.resolver.resolve("movie", {"imdbid": "0111161"})
        self.assertEqual((movie.imdbId, movie.tmdbId), ("tt0111161", "278"))
        self.assertEqual((movie.titles, movie.year), (("The Shawshank Redemption",), 1994))
        request, = self.requests()
        self.assertEqual(request.full_url, "https://cinemeta.test/meta/movie/tt0111161.json")
        self.assertIsNone(request.get_header("Authorization"))

    def test_tmdb_id_gives_localized_titles_and_does_not_send_token_to_cinemeta(self):
        resolver = MetadataResolver(
            "https://cinemeta.test", "read-access-token", tmdb_url="https://tmdb.test/3",
        )
        self.responses({
            "id": 278, "title": "The Shawshank Redemption", "original_title": "The Shawshank Redemption",
            "release_date": "1994-09-23", "external_ids": {"imdb_id": "tt0111161"},
            "alternative_titles": {"titles": [
                {"title": "Different Title", "iso_3166_1": "GB"},
                {"title": "Verurteilt", "iso_3166_1": "AT"},
            ]},
            "translations": {"translations": [
                {"iso_639_1": "de", "data": {"title": "Die Verurteilten"}},
                {"iso_639_1": "fr", "data": {"title": "Les Évadés"}},
            ]},
        }, {"meta": {"id": "tt0111161", "type": "movie"}})
        result = resolver.resolve("movie", {"tmdbid": "278"})
        self.assertEqual(result.titles, (
            "The Shawshank Redemption", "Die Verurteilten", "Verurteilt", "Different Title", "Les Évadés",
        ))
        self.assertEqual(result.germanTitles, ("Die Verurteilten", "Verurteilt"))
        self.assertEqual((result.imdbId, result.year), ("tt0111161", 1994))
        tmdb, cinemeta = self.requests()
        self.assertEqual(urlsplit(tmdb.full_url).path, "/3/movie/278")
        self.assertEqual(tmdb.get_header("Authorization"), "Bearer read-access-token")
        self.assertIsNone(cinemeta.get_header("Authorization"))

    def test_imdb_lookup_falls_back_to_tmdb_when_cinemeta_times_out(self):
        resolver = MetadataResolver("https://cinemeta.test", "token", tmdb_url="https://tmdb.test/3")
        self.responses(TimeoutError(), {"tv_results": [{"id": 1396}]}, {
            "id": 1396, "name": "Breaking Bad", "first_air_date": "2008-01-20",
            "external_ids": {"imdb_id": "tt0903747", "tvdb_id": 81189},
            "alternative_titles": {"results": [{"title": "Alternate Name", "iso_3166_1": "DE"}]},
        })
        result = resolver.resolve("series", {"imdbid": "tt0903747"}, "02", "03")
        self.assertEqual(result.titles, ("Breaking Bad", "Alternate Name"))
        self.assertEqual(result.germanTitles, ("Alternate Name",))
        self.assertEqual((result.tmdbId, result.tvdbId), ("1396", "81189"))
        self.assertEqual((result.season, result.episode), (2, 3))
        lookup = urlsplit(self.requests()[1].full_url)
        self.assertEqual(lookup.path, "/3/find/tt0903747")
        self.assertEqual(parse_qs(lookup.query), {"external_source": ["imdb_id"]})

    def test_daily_air_date_maps_to_single_episode_and_retains_date(self):
        self.responses({"meta": {"name": "Daily Show", "videos": [
            {"season": 3, "episode": 12, "released": "2024-02-28T04:00:00.000Z"},
            {"season": 3, "episode": 13, "released": "2024-02-29T04:00:00.000Z"},
        ]}})
        result = self.resolver.resolve("series", {"imdbid": "tt1234567"}, "2024", "02/29")
        self.assertEqual((result.season, result.episode, result.episodeAirDate), (3, 13, "2024-02-29"))

    def test_ambiguous_daily_schedule_keeps_date_without_guessing_an_episode(self):
        self.responses({"meta": {"name": "Daily Show", "videos": [
            {"season": 3, "episode": 12, "released": "2024-02-29"},
            {"season": 3, "episode": 13, "released": "2024-02-29"},
        ]}})
        result = self.resolver.resolve("series", {"imdbid": "tt1234567"}, "2024", "02/29")
        self.assertEqual((result.season, result.episode, result.episodeAirDate), (None, None, "2024-02-29"))

    def test_anime_absolute_episode_uses_regular_episodes_from_prior_seasons(self):
        self.responses({"meta": {"name": "Anime Title", "anime": True, "videos": [
            {"season": 0, "episode": 1}, {"season": 1, "episode": 1},
            {"season": 1, "episode": 2}, {"season": 2, "episode": 1, "released": "2024-01-01"},
        ]}})
        result = self.resolver.resolve("series", {"imdbid": "tt1234567"}, "2", "1")
        self.assertTrue(result.anime)
        self.assertEqual(result.absoluteEpisode, 3)
        self.assertIsNone(result.episodeAirDate)

    def test_valid_id_remains_available_when_provider_has_no_metadata(self):
        self.responses(OSError("unavailable"))
        result = self.resolver.resolve("movie", {"imdbid": "tt1234567"})
        self.assertEqual((result.imdbId, result.titles), ("tt1234567", ()))
        result = self.resolver.resolve("movie", {"tmdbid": "777"})
        self.assertEqual((result.tmdbId, result.titles), ("777", ()))
        self.assertEqual(len(self.requests()), 1)

    def test_invalid_ids_and_dates_fail_before_network_requests(self):
        for ids, season, episode in (
            ({"imdbid": "../../foo"}, None, None),
            ({"imdbid": "tt1234567"}, "2023", "02/29"),
            ({"imdbid": "tt1234567"}, None, "2"),
        ):
            with self.subTest(ids=ids, season=season, episode=episode), self.assertRaises(ValueError):
                self.resolver.resolve("series", ids, season, episode)
        with self.assertRaises(MetadataError):
            self.resolver.resolve("series", {})
        self.urlopen.assert_not_called()

    def test_base_url_accepts_local_fixture_path_and_rejects_bad_urls(self):
        resolver = MetadataResolver("http://fixture:8080/cinemeta/")
        self.responses({"meta": {"name": "Test Movie"}})
        resolver.resolve("movie", {"imdbid": "tt1234567"})
        request, = self.requests()
        self.assertEqual(request.full_url, "http://fixture:8080/cinemeta/meta/movie/tt1234567.json")
        for invalid in ("file:///tmp/metadata", "https://user:pass@fixture", "https://fixture?key=x", "http://fixture:0"):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "Invalid metadata base URL"):
                MetadataResolver(invalid)
