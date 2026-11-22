"""Delete path against a fake src: arr unmonitor shapes + Seerr open-request clearing.
Run: python tests/test_actions.py (no deps; never touches a real service)."""
import asyncio
import copy
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
import actions  # noqa: E402


class FakeModel:
    def __init__(self, titles):
        self.titles = titles
        self.seasons = {"se1": {"files": {"/data/TV/Show/S01E01.mkv": 1}}}
        self.files = {"/data/TV/Show/S01E01.mkv": ("s1", 1)}

    def detail(self, key):
        return {"users": [], "requests": []}


class FakeSrc:
    def __init__(self, open_reqs=None, seerr_fails=(), seerr_list_fails=False):
        self.calls = []
        self.series = {7: {"id": 7, "tvdbId": 99, "tmdbId": 0, "monitored": True,
                           "seasons": [{"seasonNumber": 0, "monitored": False}, {"seasonNumber": 1, "monitored": True},
                                       {"seasonNumber": 2, "monitored": True}]}}
        self.movies = {3: {"id": 3, "tmdbId": 11}}
        self._open = open_reqs
        self.seerr_fails = set(seerr_fails)
        self.seerr_list_fails = seerr_list_fails

    async def plex_delete(self, path):
        self.calls.append(("plex", "DELETE", path))
        return 200, ""

    async def plex_exists(self, key):
        return False

    async def arr_instances(self):
        return {"radarr": {"base": "r"}, "sonarr": {"base": "s"}}

    async def arr(self, inst, method, path, **kw):
        self.calls.append((inst["base"], method, path, copy.deepcopy(kw.get("json"))))
        if method == "GET" and path.startswith("/series/"):
            return copy.deepcopy(self.series[int(path.split("/")[2])])
        if method == "GET" and path.startswith("/movie/"):
            return copy.deepcopy(self.movies[int(path.split("/")[2])])
        if method == "GET" and path == "/episode":
            return [{"id": 501}, {"id": 502}]
        return None

    async def seerr_open_requests(self):
        self.calls.append(("seerr", "LIST"))
        if self.seerr_list_fails:
            raise RuntimeError("seerr down")
        return None if self._open is None else [dict(q) for q in self._open]

    async def seerr_delete_request(self, rid):
        self.calls.append(("seerr", "DELETE", rid))
        if rid in self.seerr_fails:
            raise RuntimeError("HTTP 500")


TITLES = {
    "s1": {"kind": "show", "title": "Show", "ids": {"tvdb": "99"}, "arr": {"app": "sonarr", "id": 7}},
    "m1": {"kind": "movie", "title": "Alpha", "ids": {"tmdb": "11"}, "arr": {"app": "radarr", "id": 3}, "versions": []},
    "m2": {"kind": "movie", "title": "NoIds", "ids": {}, "arr": {"app": "radarr", "id": 3}, "versions": []},
}
OPEN = [
    {"id": 290, "type": "tv", "status": 2, "by": "Friend", "tmdb": 555, "tvdb": 99},      # the show, by tvdb
    {"id": 291, "type": "tv", "status": 1, "by": "Other", "tmdb": 777, "tvdb": 98},       # another show
    {"id": 300, "type": "movie", "status": 1, "by": "Pal", "tmdb": 11, "tvdb": None},     # the movie
    {"id": 301, "type": "tv", "status": 2, "by": "Mixup", "tmdb": 11, "tvdb": 5},         # a show sharing the movie's tmdb number
]


def item(kind, key, title_key, **kw):
    return {"id": 1, "kind": kind, "key": key, "title_key": title_key, "label": key, "bytes": 1, **kw}


def run(src, items, unmon=True):
    async def go():
        return [res async for _, res, _ in actions.run(src, FakeModel(TITLES), {"movies": [], "shows": [], "seasons": [], "episodes": []},
                                                       items, unmon, lambda p: None)]
    return asyncio.run(go())


def test_show_unmonitors_every_season_and_clears_its_request():
    src = FakeSrc(OPEN)
    [res] = run(src, [item("show", "s1", "s1")])
    assert res["ok"], res
    puts = [c for c in src.calls if c[1] == "PUT"]
    assert [c[2] for c in puts] == ["/series/7"], puts                  # no /series/editor any more
    body = puts[0][3]
    assert body["monitored"] is False and all(s["monitored"] is False for s in body["seasons"]), body
    assert "3 seasons" in res["arr"], res["arr"]
    assert [c for c in src.calls if c[:2] == ("seerr", "DELETE")] == [("seerr", "DELETE", 290)]
    assert res["seerr"] == "Seerr: removed request #290 (Friend, approved)", res["seerr"]


def test_movie_clears_by_tmdb_never_a_show_with_the_same_number():
    src = FakeSrc(OPEN)
    [res] = run(src, [item("movie", "m1", "m1")])
    assert ("r", "PUT", "/movie/editor", {"movieIds": [3], "monitored": False}) in src.calls
    assert [c[2] for c in src.calls if c[:2] == ("seerr", "DELETE")] == [300]
    assert res["seerr"] == "Seerr: removed request #300 (Pal, pending)"


def test_movie_without_plex_ids_uses_the_arr_record():
    src = FakeSrc(OPEN)
    [res] = run(src, [item("movie", "m2", "m2")])
    assert ("r", "GET", "/movie/3", None) in src.calls
    assert res["seerr"] == "Seerr: removed request #300 (Pal, pending)"


def test_season_and_version_never_touch_seerr():
    src = FakeSrc(OPEN)
    res = run(src, [item("season", "se1", "s1", season_index=1), item("version", "v1", "m1", media_id=9)])
    assert all(r["ok"] for r in res)
    assert not [c for c in src.calls if c[0] == "seerr"], "no whole title in the batch: Seerr not even listed"
    assert all("seerr" not in r for r in res)
    # the season path is unchanged: series GET/PUT for the season flag + episode monitor
    assert ("s", "PUT", "/episode/monitor", {"episodeIds": [501, 502], "monitored": False}) in src.calls


def test_seerr_failures_never_fail_the_delete():
    src = FakeSrc(OPEN, seerr_fails={290})
    [res] = run(src, [item("show", "s1", "s1")])
    assert res["ok"] and res["seerr"].startswith("Seerr: could not remove #290"), res
    src = FakeSrc(OPEN, seerr_list_fails=True)
    [res] = run(src, [item("show", "s1", "s1")])
    assert res["ok"] and res["seerr"].startswith("Seerr: requests not checked"), res


def test_no_seerr_configured_or_nothing_open_is_quiet():
    src = FakeSrc(None)
    [res] = run(src, [item("show", "s1", "s1")])
    assert res["ok"] and res.get("seerr") is None
    src = FakeSrc([OPEN[1]])
    [res] = run(src, [item("show", "s1", "s1")])
    assert res.get("seerr") is None and not [c for c in src.calls if c[:2] == ("seerr", "DELETE")]


def test_seerr_cleared_even_without_unmonitor():
    src = FakeSrc(OPEN)
    [res] = run(src, [item("show", "s1", "s1")], unmon=False)
    assert not [c for c in src.calls if c[1] == "PUT"] and res["seerr"].startswith("Seerr: removed request #290")


if __name__ == "__main__":
    n = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn(); n += 1
            print("ok", name)
    print(f"{n} passed")
