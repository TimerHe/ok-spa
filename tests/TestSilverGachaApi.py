import json
import os
import random
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import URLError
from urllib.parse import parse_qs, urlparse

from src import silver_gacha_api as api


class _FakeResponse:
    def __init__(self, status=200, payload=None, headers=None, raw=None):
        self.status = status
        self._raw = raw if raw is not None else json.dumps(payload or {}).encode("utf-8")
        self.headers = headers or {"Content-Type": "application/json"}

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class _FakeOpener:
    def __init__(self, responses):
        self.responses = list(responses)
        self.urls = []

    def open(self, request, timeout=None):
        self.urls.append(request.full_url)
        response = self.responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        return response


def _session(**overrides):
    values = dict(
        server_id="s1", role_id="10001", user_id="u1", channel_name="mobile",
        game_version="1.0.0.0", nickname="", udid="device", root=Path("."),
        data_dir=Path("."), channel_token="SECRET_CHANNEL", hei_token="SECRET_HEI",
    )
    values.update(overrides)
    return api.LoginSession(**values)


def _payload(data):
    return {"code": 0, "data": data}


def _row(level, when, name="测试"):
    return {
        "pool_type_name": "限时剧目", "item_name": name, "item_type_name": "角色",
        "date": when, "level": level,
    }


def _fetched(pool_id, level, when, name="测试"):
    return {
        "pool_id": pool_id, "pool_name": "", "name": name, "item_type": "角色",
        "time": when, "level": level,
    }


class TestSilverGachaApi(unittest.TestCase):
    def test_session_repr_hides_tokens(self):
        text = repr(_session())
        self.assertNotIn("SECRET_CHANNEL", text)
        self.assertNotIn("SECRET_HEI", text)

    def test_authorize_request_encrypts_tokens(self):
        payload, headers, key = api.build_authorize_request(_session())
        visible = payload + json.dumps(headers, ensure_ascii=False)
        self.assertNotIn("SECRET_CHANNEL", visible)
        self.assertNotIn("SECRET_HEI", visible)
        self.assertEqual(len(key), 32)
        self.assertEqual(headers["sdk-appid"], "silver")
        self.assertEqual(headers["Lys-Client-Pub"][:4], "MFkw")

    def test_redirect_url_encodes_identity_and_signs(self):
        url = api.build_redirect_url(_session(), "ticket", "2001", 1700000000)
        parsed = urlparse(url)
        query = parse_qs(parsed.query)
        self.assertEqual(parsed.path, "/gacha/redirect")
        self.assertEqual(query["role_id"], ["10001"])
        self.assertEqual(query["pool_id"], ["2001"])
        self.assertEqual(query["ticket"], ["ticket"])
        self.assertRegex(query["sign"][0], r"^[0-9a-f]{32}$")

    def test_retry_after_is_bounded(self):
        self.assertEqual(api._retry_after_ms({}), 0)
        self.assertEqual(api._retry_after_ms({"retry-after": "2"}), 2000)
        self.assertEqual(api._retry_after_ms({"retry-after": "999"}), 30000)
        self.assertEqual(api._retry_after_ms({"retry-after": "bad"}), 0)

    def test_fetch_page_retries_busy_then_returns_payload(self):
        busy = _FakeResponse(429, {"code": -7429}, headers={"retry-after": "1"})
        good = _FakeResponse(200, _payload({"log_data": []}))
        opener = _FakeOpener([busy, good])
        slept = []
        result = api.fetch_page(
            "secret-token", 1, "", opener=opener, sleep=slept.append,
            rng=random.Random(7),
        )
        self.assertEqual(result["data"]["log_data"], [])
        self.assertEqual(len(opener.urls), 2)
        self.assertEqual(len(slept), 2)
        self.assertGreaterEqual(slept[-1], 1.0)
        self.assertTrue(all("secret-token" not in url for url in opener.urls))

    def test_fetch_page_cancels_before_network(self):
        opener = _FakeOpener([])
        with self.assertRaises(api.SilverGachaError) as caught:
            api.fetch_page(
                "token", 1, "", opener=opener, sleep=lambda _: None,
                should_cancel=lambda: True,
            )
        self.assertEqual(caught.exception.code, "cancelled")
        self.assertEqual(opener.urls, [])

    def test_fetch_page_network_failure_is_explicit(self):
        opener = _FakeOpener([URLError("offline")])
        with self.assertRaises(api.SilverGachaError) as caught:
            api.fetch_page(
                "token", 1, "", opener=opener, sleep=lambda _: None,
                rng=random.Random(7),
            )
        self.assertEqual(caught.exception.code, "network")

    @patch.object(api, "get_pool_token", return_value="pool-token")
    @patch.object(api, "authorize", return_value="ticket")
    def test_fetch_pool_paginates_and_normalises_rows(self, _authorize, _token):
        first = _FakeResponse(200, _payload({
            "log_data": [_row(3, "2026-01-02 00:00:00", "新")],
            "next_cursor": "cursor-2",
        }))
        second = _FakeResponse(200, _payload({
            "log_data": [_row(1, "2026-01-01 00:00:00", "旧")],
            "next_cursor": "",
        }))
        opener = _FakeOpener([first, second])
        progress = []
        rows = api.fetch_pool(
            _session(), "2001", progress=progress.append, opener=opener,
            sleep=lambda _: None, rng=random.Random(8),
        )
        self.assertEqual([row["name"] for row in rows], ["新", "旧"])
        self.assertEqual(rows[0]["level"], 3)
        self.assertEqual(rows[1]["time"], "2026-01-01 00:00:00")
        self.assertEqual(len(opener.urls), 2)
        self.assertIn("cursor=cursor-2", opener.urls[1])
        self.assertTrue(any("第 2 页" in message for message in progress))

    @patch.object(api, "get_pool_token", return_value="pool-token")
    @patch.object(api, "authorize", return_value="ticket")
    def test_fetch_pool_rejects_repeated_cursor(self, _authorize, _token):
        response = lambda: _FakeResponse(200, _payload({
            "log_data": [_row(3, "2026-01-02 00:00:00")], "next_cursor": "same",
        }))
        opener = _FakeOpener([response(), response()])
        with self.assertRaises(api.SilverGachaError) as caught:
            api.fetch_pool(
                _session(), "2001", opener=opener, sleep=lambda _: None,
                rng=random.Random(8),
            )
        self.assertEqual(caught.exception.code, "api")
        self.assertEqual(len(opener.urls), 2)

    @patch.object(api, "load_session")
    def test_sync_all_can_cancel_and_wipes_session(self, load):
        session = _session()
        load.return_value = session
        with patch.object(api, "fetch_pool") as fetch:
            with self.assertRaises(api.SilverGachaError) as caught:
                api.sync_all(should_cancel=lambda: True)
        self.assertEqual(caught.exception.code, "cancelled")
        fetch.assert_not_called()
        self.assertEqual((session.channel_token, session.hei_token), ("", ""))

    @patch.object(api, "load_session")
    def test_sync_all_orders_records_and_stops_on_fatal_error(self, load):
        session = _session(role_id="777")
        load.return_value = session
        seen = []

        def fake_fetch(_session, pool_id, **_kwargs):
            seen.append(pool_id)
            if pool_id == "2001":
                return [
                    _fetched("2001", 3, "2026-01-02 00:00:00", "新"),
                    _fetched("2001", 4, "2026-01-01 00:00:00", "旧"),
                ]
            if pool_id == "3001":
                raise api.SilverGachaError("登录态失效", "auth", fatal=True)
            return []

        with patch.object(api, "fetch_pool", side_effect=fake_fetch):
            result = api.sync_all(session=session)
        self.assertEqual(seen, ["2001", "1001", "3001"])
        self.assertEqual(result.uid, "777")
        self.assertEqual([row["name"] for row in result.records], ["旧", "新"])
        self.assertEqual(result.fetched, 2)
        self.assertEqual([error["pool_id"] for error in result.errors], ["3001"])
        self.assertEqual((session.channel_token, session.hei_token), ("", ""))

    @patch.object(api, "load_session")
    def test_sync_all_keeps_other_pools_after_a_nonfatal_error(self, load):
        session = _session()
        load.return_value = session

        def fake_fetch(_session, pool_id, **_kwargs):
            if pool_id == "2001":
                raise api.SilverGachaError("该卡池暂不可用", "api")
            return [_fetched(pool_id, 3, "2026-01-01 00:00:00", "固定")]

        with patch.object(api, "fetch_pool", side_effect=fake_fetch):
            result = api.sync_all(session=session)
        self.assertEqual([error["pool_id"] for error in result.errors], ["2001"])
        self.assertEqual(len(result.records), 4)
        self.assertEqual(result.records[0]["pool_id"], "1001")

    def test_global_session_authorize_and_redirect_use_global_endpoints(self):
        session = _session(
            server_id="976",
            channel_name="email",
            client_edition="global",
            region="asia",
            gacha_host="pd-release-asia-gacha.silverpalacegame.com",
            authorize_url=api.GLOBAL_SDK_AUTHORIZE_URL,
            dc_app_id=api.GLOBAL_SDK_DC_APP_ID,
        )
        _, headers, _ = api.build_authorize_request(session)
        self.assertEqual(headers["Lys-DcAppId"], api.GLOBAL_SDK_DC_APP_ID)
        url = api.build_redirect_url(session, "ticket", "2001", 1700000000)
        parsed = urlparse(url)
        query = parse_qs(parsed.query)
        self.assertEqual(parsed.netloc, "pd-release-asia-gacha.silverpalacegame.com")
        self.assertEqual(query["region"], ["asia"])
        self.assertEqual(query["world_id"], ["976"])

    @patch.object(api, "get_pool_token", return_value="pool-token")
    @patch.object(api, "authorize", return_value="ticket")
    def test_fetch_pool_uses_session_gacha_host(self, _authorize, _token):
        session = _session(
            client_edition="global",
            region="na",
            gacha_host="pd-release-na-gacha.silverpalacegame.com",
            authorize_url=api.GLOBAL_SDK_AUTHORIZE_URL,
            dc_app_id=api.GLOBAL_SDK_DC_APP_ID,
        )
        opener = _FakeOpener([_FakeResponse(200, _payload({"log_data": [], "next_cursor": ""}))])
        rows = api.fetch_pool(
            session, "2001", opener=opener, sleep=lambda _: None, rng=random.Random(3),
        )
        self.assertEqual(rows, [])
        self.assertEqual(len(opener.urls), 1)
        self.assertEqual(urlparse(opener.urls[0]).netloc, "pd-release-na-gacha.silverpalacegame.com")

    def test_detect_client_edition_and_global_region_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "Silver Palace"
            cn_data = root / "SilverPalace" / "Saved" / "HeSDK" / "Data"
            glb_data = root / "SilverPalace" / "Saved" / "HeSDKGlobal" / "Data"
            cn_data.mkdir(parents=True)
            glb_data.mkdir(parents=True)
            self.assertEqual(api.detect_client_edition(root, cn_data), "cn")
            self.assertEqual(api.detect_client_edition(root, glb_data), "global")

            # Without logs or webcache, known world_id falls back and unknown returns empty.
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("SILVER_PALACE_GACHA_REGION", None)
                self.assertEqual(api.detect_global_region(glb_data, server_id="976"), "asia")
                self.assertEqual(api.detect_global_region(glb_data, server_id="9999"), "")

                # Webcache History matches world_id when logs are absent, and
                # ignores entries whose world_id belongs to a different server.
                history = root / "SilverPalace" / "Saved" / "webcache_6613" / "Default" / "History"
                history.parent.mkdir(parents=True)
                history.write_bytes(
                    b"prefix https://pd-release-eu-gacha.silverpalacegame.com/gacha/redirect?"
                    b"region=eu&world_id=888&sign=abc suffix"
                )
                self.assertEqual(api.detect_global_region(glb_data, server_id="888"), "eu")
                self.assertEqual(api.detect_global_region(glb_data, server_id="976"), "asia")
                self.assertEqual(api.detect_global_region(glb_data, server_id="9999"), "")

                # netsilver log takes precedence over older webcache history.
                logs_dir = root / "SilverPalace" / "Saved" / "Logs"
                logs_dir.mkdir(parents=True)
                (logs_dir / "netsilver_20261225.log").write_text(
                    "Connected to pd-release-na-gatesvr02.silverpalacegame.com:30025\n",
                    encoding="utf-8",
                )
                self.assertEqual(api.detect_global_region(glb_data, server_id="888"), "na")

            # Explicit environment variable overrides detected region.
            with patch.dict(os.environ, {"SILVER_PALACE_GACHA_REGION": "hmt"}):
                self.assertEqual(api.detect_global_region(glb_data, server_id="888"), "hmt")

    def test_discover_game_roots_prefers_recent_client_and_respects_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            cn_root = Path(tmp) / "CN" / "Silver Palace"
            glb_root = Path(tmp) / "GLB" / "Silver Palace"
            cn_data = cn_root / "SilverPalace" / "Saved" / "HeSDK" / "Data"
            glb_data = glb_root / "SilverPalace" / "Saved" / "HeSDKGlobal" / "Data"
            for data_dir, mtime in ((cn_data, 1000.0), (glb_data, 2000.0)):
                data_dir.mkdir(parents=True)
                kv_file = data_dir / "HeSDK"
                kv_file.write_bytes(b"12345678")
                (data_dir / "HeSDK.crc").write_bytes(b"12345678")
                os.utime(kv_file, (mtime, mtime))

            with patch.object(api, "_binding_candidates", return_value=[cn_root, glb_root]), \
                    patch.dict(os.environ, {}, clear=False):
                os.environ.pop("SILVER_PALACE_GAME", None)
                roots = api.discover_game_roots()
            self.assertEqual([r[1] for r in roots], [glb_data.resolve(), cn_data.resolve()])

            with patch.object(api, "_binding_candidates", return_value=[cn_root, glb_root]), \
                    patch.dict(os.environ, {"SILVER_PALACE_GAME": str(cn_root)}):
                roots = api.discover_game_roots()
            self.assertEqual([r[1] for r in roots], [cn_data.resolve(), glb_data.resolve()])

    def test_load_session_global_configures_endpoints_and_rejects_unknown_region(self):
        def encode_varint(n: int) -> bytes:
            out = bytearray()
            while True:
                b = n & 0x7F
                n >>= 7
                if n:
                    out.append(b | 0x80)
                else:
                    out.append(b)
                    return bytes(out)

        def encode_kv(entries: dict[str, str]) -> tuple[bytes, bytes]:
            body = bytearray(encode_varint(len(entries)))
            for key, value in entries.items():
                kb = key.encode("utf-8")
                vb = value.encode("utf-8")
                vfield = encode_varint(len(vb)) + vb
                body.extend(encode_varint(len(kb)) + kb + encode_varint(len(vfield)) + vfield)
            kv = struct.pack("<I", len(body)) + bytes(body)
            crc = struct.pack("<II", 0, 1)
            return kv, crc

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "SilverPalaceLauncherGlobal" / "Silver Palace"
            data_dir = root / "SilverPalace" / "Saved" / "HeSDKGlobal" / "Data"
            data_dir.mkdir(parents=True)
            kv, crc = encode_kv({
                "HeSDKAccount.HeSDKUserInfo_onekey": "encrypted",
                "HeSDKUserInfo.HeSDKGameServerId": "7777",
                "HeSDKUserInfo.HeSDKGameRoleId": "role42",
                "HeSDKUserInfo.HeSDKGameUserId": "user42",
                "HeSDKMetaInfo.LastVersion": "1.0.1.0",
            })
            (data_dir / "HeSDK").write_bytes(kv)
            (data_dir / "HeSDK.crc").write_bytes(crc)
            fake_user = {"ChannelToken": "ctok", "HeiToken": "htok", "ChannelName": "email"}

            with patch.object(api, "decrypt_session_value", return_value=fake_user), \
                    patch.object(api, "read_device_udid", return_value="udid-global") as udid_mock, \
                    patch.dict(os.environ, {}, clear=False):
                os.environ.pop("SILVER_PALACE_GACHA_REGION", None)
                with self.assertRaises(api.SilverGachaError) as caught:
                    api.load_session(roots=[root])
                self.assertEqual(caught.exception.code, "no_region")
                udid_mock.assert_called_with("global")

                logs_dir = root / "SilverPalace" / "Saved" / "Logs"
                logs_dir.mkdir(parents=True)
                (logs_dir / "netsilver_20261225.log").write_text(
                    "Connected to pd-release-eu-gatesvr01.silverpalacegame.com:30030\n",
                    encoding="utf-8",
                )
                session = api.load_session(roots=[root])
                self.assertEqual(session.client_edition, "global")
                self.assertEqual(session.region, "eu")
                self.assertEqual(session.gacha_host, "pd-release-eu-gacha.silverpalacegame.com")
                self.assertEqual(session.authorize_url, api.GLOBAL_SDK_AUTHORIZE_URL)
                self.assertEqual(session.dc_app_id, api.GLOBAL_SDK_DC_APP_ID)
                self.assertEqual(session.role_id, "role42")


if __name__ == "__main__":
    unittest.main()
