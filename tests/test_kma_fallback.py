"""기상청 호출 실패 시 폴백(이전 값·예시 값)과 키 노출 방지를 확인한다.

외부 네트워크는 부르지 않는다: backend.main.requests.get 을 가짜로 바꾼다. DB 에도 쓰지 않는다.
실행: .venv/Scripts/python.exe -m unittest tests.test_kma_fallback -v
"""
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest import mock

# 모듈을 불러오기 전에 DB 를 임시 파일로 돌린다(혹시 적재가 불려도 실제 DB 는 건드리지 않게)
os.environ["MYAISKY_DB"] = os.path.join(tempfile.mkdtemp(), "test_weather_logs.db")

import requests  # noqa: E402

import backend.main as m  # noqa: E402

FAKE_KEY = "FAKE_SECRET_KEY_ABC123"


class FakeResp:
    def __init__(self, url, status=200, payload=None, text=None):
        self.url, self.status_code, self._payload = url, status, payload
        self.text = text if text is not None else ""

    def raise_for_status(self):
        if self.status_code >= 400:
            # 실제 requests 처럼 예외 문구에 키가 든 URL 을 넣는다
            raise requests.HTTPError(f"{self.status_code} Client Error: for url: {self.url}", response=self)

    def json(self):
        if self._payload is None:
            raise ValueError("not json")
        return self._payload


def _url(url, params):
    return f"{url}?serviceKey={params.get('serviceKey')}&base_date={params.get('base_date')}"


def _ok(items):
    return {"response": {"header": {"resultCode": "00", "resultMsg": "NORMAL_SERVICE"},
                         "body": {"items": {"item": items}}}}


def normal_get(url, params=None, timeout=None, **_):
    """세 API 를 그럴듯하게 흉내 낸다."""
    op = url.rsplit("/", 1)[-1]
    bd, bt = params["base_date"], params["base_time"]
    now = datetime.now(m.KST).replace(minute=0, second=0, microsecond=0)
    if op == "getUltraSrtNcst":
        items = [{"baseDate": bd, "baseTime": bt, "category": c, "obsrValue": v}
                 for c, v in (("T1H", "5.4"), ("REH", "60"), ("WSD", "1.8"), ("RN1", "0"), ("PTY", "0"))]
    elif op == "getUltraSrtFcst":
        items = []
        for h in range(1, 7):
            t = now + timedelta(hours=h)
            for c, v in (("T1H", "6.0"), ("SKY", "4"), ("PTY", "0")):
                items.append({"fcstDate": t.strftime("%Y%m%d"), "fcstTime": t.strftime("%H%M"),
                              "category": c, "fcstValue": v})
    elif op == "getVilageFcst":
        items = []
        for h in range(-3, 30):
            t = now + timedelta(hours=h)
            items.append({"fcstDate": t.strftime("%Y%m%d"), "fcstTime": t.strftime("%H%M"),
                          "category": "TMP", "fcstValue": "7"})
    else:
        raise AssertionError(op)
    return FakeResp(_url(url, params), payload=_ok(items))


def status_get(status):
    def g(url, params=None, timeout=None, **_):
        return FakeResp(_url(url, params), status=status, text="Forbidden")
    return g


def xml_get(url, params=None, timeout=None, **_):
    xml = ("<OpenAPI_ServiceResponse><cmmMsgHeader><errMsg>SERVICE ERROR</errMsg>"
           "<returnAuthMsg>LIMITED_NUMBER_OF_SERVICE_REQUESTS_EXCEEDS_ERROR</returnAuthMsg>"
           "</cmmMsgHeader></OpenAPI_ServiceResponse>")
    return FakeResp(_url(url, params), payload=None, text=xml)


def timeout_get(url, params=None, timeout=None, **_):
    raise requests.Timeout(f"HTTPSConnectionPool: Read timed out. url={_url(url, params)}")


class KmaFallbackTest(unittest.TestCase):
    def setUp(self):
        m._cache.update(data=None, at=0.0)
        m._last_good["data"] = None
        m._past_cache.clear()
        m._vilage_cache.clear()
        m._logs.clear()
        self.patches = [
            mock.patch.object(m, "KMA_KEY", FAKE_KEY),
            mock.patch.object(m, "save_to_db", return_value=None),
            mock.patch.object(m, "grid_area_name", return_value="서울특별시 종로구 와룡동"),
        ]
        for p in self.patches:
            p.start()
        self.addCleanup(mock.patch.stopall)

    def assertNoKeyInLogs(self):
        for e in m._logs:
            self.assertNotIn(FAKE_KEY, e.message, e.message)

    def _prime_good(self):
        with mock.patch.object(m.requests, "get", side_effect=normal_get):
            w = m.get_weather(force=True)
        self.assertFalse(w.stale)
        return w

    # ① HTTP 403 → 키 없는 예외 + 이전 값(stale)
    def test_403_uses_last_good_and_hides_key(self):
        good = self._prime_good()
        with mock.patch.object(m.requests, "get", side_effect=status_get(403)):
            with self.assertRaises(m.KmaError) as cm:
                m._kma_call("getUltraSrtNcst", datetime.now(m.KST), "00", retry_hours=0)
            self.assertNotIn(FAKE_KEY, str(cm.exception))
            self.assertIn("403", str(cm.exception))
            w = m.get_weather(force=True)
        self.assertTrue(w.stale)
        self.assertEqual(w.temperature, good.temperature)
        self.assertEqual(w.source, m.SOURCE_KMA)
        self.assertNoKeyInLogs()

    # ② 이전 값이 없으면 예시 데이터
    def test_no_last_good_uses_demo(self):
        with mock.patch.object(m.requests, "get", side_effect=status_get(403)):
            w = m.get_weather(force=True)
        self.assertEqual(w.source, "예시 데이터")
        self.assertTrue(w.trend)
        self.assertNoKeyInLogs()

    # ③ XML 응답(트래픽 초과 등)
    def test_xml_response(self):
        with mock.patch.object(m.requests, "get", side_effect=xml_get):
            with self.assertRaises(m.KmaError) as cm:
                m._kma_call("getUltraSrtNcst", datetime.now(m.KST), "00", retry_hours=0)
            self.assertIn("JSON 이 아님", str(cm.exception))
        good = self._prime_good()
        with mock.patch.object(m.requests, "get", side_effect=xml_get):
            w = m.get_weather(force=True)
        self.assertTrue(w.stale)
        self.assertEqual(w.temperature, good.temperature)
        self.assertNoKeyInLogs()

    # ④ 타임아웃 → 키 없는 KmaError, 폴백
    def test_timeout(self):
        with mock.patch.object(m.requests, "get", side_effect=timeout_get):
            with self.assertRaises(m.KmaError) as cm:
                m._kma_call("getUltraSrtNcst", datetime.now(m.KST), "00", retry_hours=0)
            self.assertNotIn(FAKE_KEY, str(cm.exception))
            self.assertIn("Timeout", str(cm.exception))
            w = m.get_weather(force=True)
        self.assertEqual(w.source, "예시 데이터")
        self.assertNoKeyInLogs()

    # 빈 응답(resultCode 00 인데 items 없음)도 예측 가능한 KmaError
    def test_empty_items(self):
        def empty_get(url, params=None, timeout=None, **_):
            return FakeResp(_url(url, params), payload={"response": {
                "header": {"resultCode": "00", "resultMsg": "NORMAL_SERVICE"}, "body": {"items": ""}}})
        with mock.patch.object(m.requests, "get", side_effect=empty_get):
            with self.assertRaises(m.KmaError):
                m._kma_call("getUltraSrtNcst", datetime.now(m.KST), "00", retry_hours=0)

    # ⑤ 정상 응답 → stale 아님
    def test_normal(self):
        w = self._prime_good()
        self.assertEqual(w.temperature, 5.4)
        self.assertEqual(w.condition, "흐림")
        self.assertEqual(w.source, m.SOURCE_KMA)
        self.assertGreater(len(w.trend), 1)
        self.assertNoKeyInLogs()

    # ⑥ 그래프(단기예보)만 실패해도 현재값은 유지
    def test_trend_failure_keeps_current(self):
        def get(url, params=None, timeout=None, **kw):
            if url.endswith("getVilageFcst"):
                return status_get(500)(url, params)
            return normal_get(url, params)
        with mock.patch.object(m.requests, "get", side_effect=get):
            w = m.get_weather(force=True)
        self.assertFalse(w.stale)
        self.assertEqual(w.source, m.SOURCE_KMA)
        self.assertEqual(w.temperature, 5.4)
        self.assertEqual(w.trend[w.trend_now].temperature, 5.4)
        self.assertNoKeyInLogs()

    # 수집 스레드는 예외가 나도 죽지 않는다
    def test_collector_survives(self):
        calls = []

        def boom(force=False):
            calls.append(1)
            m._stop.set()
            raise RuntimeError("boom")
        with mock.patch.object(m, "get_weather", side_effect=boom):
            m._stop.clear()
            m._collector()  # 예외가 밖으로 나오지 않아야 한다
        m._stop.clear()
        self.assertEqual(len(calls), 1)
        self.assertTrue(any(e.agent == "Scheduler" and e.level == "ERROR" for e in m._logs))


if __name__ == "__main__":
    unittest.main()
