import datetime
import os
import json
import io
import sys
import tempfile
import unittest
from unittest import mock
from argparse import Namespace
from contextlib import redirect_stdout, redirect_stderr

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import api  # noqa: E402
import cmd_weeks


class ApiHelpersTest(unittest.TestCase):
    def test_parse_day_start(self):
        self.assertEqual(api.parse_day_start("261026"), datetime.date(2026, 10, 26))

    def test_find_week(self):
        weeks = [{"id": 2, "start": datetime.date(2026, 11, 2), "end": datetime.date(2026, 11, 8)},
                 {"id": 1, "start": datetime.date(2026, 10, 26), "end": datetime.date(2026, 11, 1)}]
        self.assertEqual(api.find_week(datetime.date(2026, 10, 30), weeks)["id"], 1)
        self.assertEqual(api.find_week(datetime.date(2026, 11, 8), weeks)["id"], 2)
        self.assertIsNone(api.find_week(datetime.date(2026, 12, 1), weeks))

    def test_parse_title_date(self):
        self.assertEqual(api.parse_title_date("2026.11.16-2026.11.22"),
                         (datetime.date(2026, 11, 16), datetime.date(2026, 11, 22)))
        self.assertIsNone(api.parse_title_date(""))
        self.assertIsNone(api.parse_title_date("2026.11.23-2026.11.16"))

    def _fake_weeks(self):
        return [{"id": 149, "school": "稻香湖", "title": "2026.11.09-2026.11.15",
                 "start": datetime.date(2026, 11, 9), "end": datetime.date(2026, 11, 15)}]

    def _patch_get(self, mapping):
        original = api._get
        calls = []

        def fake_get(path, params=None, timeout=15):
            week_id = (params or {}).get("week_id")
            calls.append(week_id)
            if week_id not in mapping:
                raise api.NotFoundError(f"week {week_id} not found")
            return {"title_date": mapping[week_id]}

        api._get = fake_get
        self.addCleanup(setattr, api, "_get", original)
        return calls

    def test_probe_week_finds_unlisted_week(self):
        self._patch_get({150: "2026.11.16-2026.11.22", 151: "2026.11.23-2026.11.29"})
        week = api.probe_week(datetime.date(2026, 11, 18), self._fake_weeks())
        self.assertEqual(week["id"], 150)
        self.assertEqual(week["start"], datetime.date(2026, 11, 16))
        self.assertEqual(week["end"], datetime.date(2026, 11, 22))
        self.assertEqual(week["title"], "2026.11.16-2026.11.22")

    def test_probe_week_stops_when_week_missing(self):
        self._patch_get({151: "2026.11.23-2026.11.29"})
        self.assertIsNone(api.probe_week(datetime.date(2026, 12, 20), self._fake_weeks()))

    def test_probe_week_stops_when_passed_target_date(self):
        calls = self._patch_get({151: "2026.11.23-2026.11.29", 152: "2026.11.30-2026.12.06"})
        self.assertIsNone(api.probe_week(datetime.date(2026, 11, 18), self._fake_weeks()))
        self.assertEqual(calls, [150, 151])

    def test_probe_week_propagates_network_error(self):
        original = api._get

        def fail_get(path, params=None, timeout=15):
            raise api.ApiError("网络请求失败: timeout")

        api._get = fail_get
        self.addCleanup(setattr, api, "_get", original)
        with self.assertRaises(api.ApiError):
            api.probe_week(datetime.date(2026, 11, 18), self._fake_weeks())

    def test_probe_week_handles_unsorted_weeks(self):
        weeks = [
            {"id": 148, "school": "稻香湖", "title": "2026.11.02-2026.11.08",
             "start": datetime.date(2026, 11, 2), "end": datetime.date(2026, 11, 8)},
            {"id": 149, "school": "稻香湖", "title": "2026.11.09-2026.11.15",
             "start": datetime.date(2026, 11, 9), "end": datetime.date(2026, 11, 15)},
        ]
        calls = self._patch_get({150: "2026.11.16-2026.11.22"})
        self.assertIsNone(api.probe_week(datetime.date(2026, 11, 12), weeks))
        self.assertEqual(calls, [])
        week = api.probe_week(datetime.date(2026, 11, 18), weeks)
        self.assertEqual(week["id"], 150)

    def test_probe_newer_weeks(self):
        self._patch_get({150: "2026.11.16-2026.11.22", 152: "2026.11.23-2026.11.29"})
        newer = api.probe_newer_weeks(self._fake_weeks())
        self.assertEqual([w["id"] for w in newer], [152, 150])

    def test_probe_week_tolerates_gapped_ids(self):
        # 历史 id 有跳号，150 不存在但 151 才是下一周
        calls = self._patch_get({151: "2026.11.23-2026.11.29"})
        week = api.probe_week(datetime.date(2026, 11, 25), self._fake_weeks())
        self.assertEqual(week["id"], 151)
        self.assertEqual(calls, [150, 151])

    def test_probe_week_skips_known_range(self):
        self._patch_get({150: "2026.11.16-2026.11.22"})
        self.assertIsNone(api.probe_week(datetime.date(2026, 11, 10), self._fake_weeks()))

    def test_probe_week_cost_is_bounded(self):
        # 只有 150 真实存在：再往后连续两个 id 不存在就放弃，
        # 与列表停更多久无关（不会随日期推移无限试探）。
        calls = self._patch_get({150: "2026.11.16-2026.11.22"})
        self.assertIsNone(api.probe_week(datetime.date(2027, 6, 1), self._fake_weeks()))
        self.assertEqual(calls, [150, 151, 152])

    def test_probe_week_respects_limit(self):
        mapping = {150 + i: "2026.11.16-2026.11.22" for i in range(10)}
        calls = self._patch_get(mapping)
        self.assertIsNone(api.probe_week(datetime.date(2027, 6, 1), self._fake_weeks(), limit=3))
        self.assertEqual(calls, [150, 151, 152])

    def _response(self, status, body):
        response = api.requests.Response()
        response.status_code = status
        response._content = json.dumps(body).encode()
        return response

    def test_confirmed_missing_id_is_not_retried_and_probe_continues(self):
        missing = self._response(404, {"code": 11911})
        found = self._response(200, {"code": 200, "data": {"title_date": "2026.11.23-2026.11.29"}})
        with mock.patch.object(api, "CACHE_TTL", 0), mock.patch.object(
            api.requests, "get", side_effect=[missing, found]
        ) as get:
            week = api.probe_week(datetime.date(2026, 11, 25), self._fake_weeks())
        self.assertEqual(week["id"], 151)
        self.assertEqual([c.kwargs["params"]["week_id"] for c in get.call_args_list], [150, 151])

    def test_unrelated_errors_are_not_cached_or_counted_as_missing(self):
        for status, code in [(404, 404), (403, 11911), (200, 11911), (200, 12345)]:
            with self.subTest(status=status, code=code), tempfile.TemporaryDirectory() as tmp:
                with mock.patch.object(api, "CACHE_DIR", api.Path(tmp)), mock.patch.object(
                    api, "CACHE_TTL", 1800
                ), mock.patch.object(api.requests, "get", return_value=self._response(status, {"code": code})) as get:
                    for _ in range(2):
                        with self.assertRaises(api.ApiError) as caught:
                            api.probe_week(datetime.date(2026, 11, 18), self._fake_weeks())
                        self.assertNotIsInstance(caught.exception, api.NotFoundError)
                    self.assertEqual(get.call_count, 2)
                    self.assertEqual(list(api.CACHE_DIR.iterdir()), [])

    def test_other_endpoint_404_is_not_a_missing_week(self):
        with mock.patch.object(api.requests, "get", return_value=self._response(404, {"code": 11911})) as get:
            with self.assertRaisesRegex(api.ApiError, "HTTP 404") as caught:
                api._fetch("api/info/canteen_week_list", {}, 1)
        self.assertNotIsInstance(caught.exception, api.NotFoundError)
        get.assert_called_once()

    def test_legacy_negative_cache_is_ignored(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(api, "CACHE_DIR", api.Path(tmp)), mock.patch.object(
            api, "CACHE_TTL", 1800
        ):
            path, params = "api/info/canteen_item_list", {"week_id": 150}
            api._cache_path(path, params).write_text('{"__dlmenu_error__":"HTTP 403"}', encoding="utf-8")
            with mock.patch.object(api, "_fetch", return_value={"title_date": "2026.11.16-2026.11.22"}) as fetch:
                self.assertIn("title_date", api._get(path, params))
                fetch.assert_called_once()

    def test_transient_failures_can_retry(self):
        for failure in (self._response(429, {}), self._response(503, {}), api.requests.Timeout()):
            with self.subTest(failure=failure), mock.patch.object(api.time, "sleep") as sleep:
                ok = self._response(200, {"code": 200, "data": {}})
                with mock.patch.object(api.requests, "get", side_effect=[failure, ok]) as get:
                    self.assertEqual(api._fetch("api/info/canteen_item_list", {}, 1), {})
                self.assertEqual(get.call_count, 2)
                sleep.assert_called_once_with(0.8)

    def test_missing_cache_expires_before_success_cache(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(api, "CACHE_DIR", api.Path(tmp)), mock.patch.object(
            api, "CACHE_TTL", 1800
        ):
            path, params = "api/info/canteen_item_list", {"week_id": 999}
            missing = self._response(404, {"code": 11911})
            found = self._response(200, {"code": 200, "data": {}})
            with mock.patch.object(api.requests, "get", side_effect=[missing, found]) as get:
                for _ in range(2):
                    with self.assertRaises(api.NotFoundError) as caught:
                        api._get(path, params)
                    self.assertEqual(caught.exception.code, 11911)
                self.assertEqual(get.call_count, 1)
                cp = api._cache_path(path, params)
                expired = cp.stat().st_mtime - api.NOT_FOUND_TTL - 1
                os.utime(cp, (expired, expired))
                self.assertEqual(api._get(path, params), {})
                self.assertEqual(get.call_count, 2)

    def test_weeks_keeps_partial_results_and_warns_on_stderr(self):
        weeks = self._fake_weeks()
        clock = mock.Mock()
        clock.date.today.return_value = weeks[0]["end"] + datetime.timedelta(days=1)
        with mock.patch.object(cmd_weeks, "list_weeks", return_value=weeks), mock.patch.object(
            api, "_get", side_effect=[{"title_date": "2026.11.16-2026.11.22"}, api.ApiError("timeout")]
        ), mock.patch.object(cmd_weeks, "datetime", clock), redirect_stdout(io.StringIO()) as out, redirect_stderr(
            io.StringIO()
        ) as err:
            cmd_weeks.cmd_weeks(Namespace(limit=None, json=True, link=False))
        self.assertEqual([week["id"] for week in json.loads(out.getvalue())], [150, 149])
        self.assertIn("周菜单列表可能不完整：timeout", err.getvalue())

    def test_flatten_skips_placeholders(self):
        grouped = [{"row": [{"name_sc": "米饭"}, {"name_sc": "空占位"}]}, {"row": [{"name_sc": "馒头"}]}]
        self.assertEqual([d["name_sc"] for d in api._flatten(grouped)], ["米饭", "馒头"])
        self.assertEqual(len(api._flatten([{"name_sc": "水煮鸡片"}])), 1)

    def test_dish_allergens(self):
        d = api._dish({"name_sc": "猪肉茴香包", "name_en": "Pork Buns", "calorie": "213Kcal",
                       "allergen": "5,3"}, "中式", "Chinese style")
        self.assertEqual(d["allergens"], ["小麦", "猪肉"])
        self.assertEqual(d["allergen_codes"], [5, 3])


if __name__ == "__main__":
    unittest.main()
