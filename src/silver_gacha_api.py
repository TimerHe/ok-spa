"""Read Silver Palace gacha history from the official CN Windows service.

The request flow follows the public behaviour documented by the NekoGame
project, but this is an independent Python implementation. A sync is only
started from an explicit user action while the game is running and logged in.
Login tokens stay in memory: they are never logged, returned to the UI, or
written to the gacha store.
"""
from __future__ import annotations

import base64
import ctypes
import hashlib
import json
import os
import random
import re
import struct
import time
import urllib.error
import urllib.parse
import urllib.request
import winreg
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

from cryptography.hazmat.primitives import hashes, padding, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from src import gacha_analysis

SDK_AUTHORIZE_URL = "https://loginapi.leyuansu.com/v3/api/v3/passport/authorize"
SDK_DC_APP_ID = "silver_pccn_prod"
GACHA_HOST = "pd-release-cn-gacha.happyelement.com.cn"
GACHA_LIST_PATH = "/server/index.php/gacha/get_list"

# These are application protocol constants, not user credentials. They are
# needed to talk to the same official endpoint as the game's web tools.
_SDK_SERVER_PUBLIC_KEY = (
    "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEkd8yy112w3su3dipez5r14KmsZ1U7Yz4lWB6KOwQgbS"
    "g5i2/c6c1qwPaVvNngZq5TNw6itYAlIn7U5MrLcT5GQ=="
)
_P256_SPKI_PREFIX = bytes.fromhex(
    "3059301306072a8648ce3d020106082a8648ce3d030107034200"
)
# Public application signing material used by the redirect URL. Overridable
# for local diagnostics without changing the packaged code.
_GACHA_SIGNING_KEY = "x8flJNZFMnUbEoJtueR2cyr0ytNEfs7h"

MAX_PAGES = 1000
MAX_IMPORT_BYTES = 20 * 1024 * 1024


class SilverGachaError(RuntimeError):
    """A user-presentable sync error. ``code`` is for tests and flow control."""

    def __init__(self, message: str, code: str = "api", *, fatal: bool = False):
        super().__init__(message)
        self.code = code
        self.fatal = fatal


@dataclass
class LoginSession:
    server_id: str
    role_id: str
    user_id: str
    channel_name: str
    game_version: str
    nickname: str
    udid: str
    root: Path
    data_dir: Path
    channel_token: str = field(repr=False)
    hei_token: str = field(repr=False)

    def wipe(self) -> None:
        self.channel_token = ""
        self.hei_token = ""


@dataclass
class SyncResult:
    uid: str
    records: list[dict]
    errors: list[dict]
    fetched: int = 0


def _decode_text(value) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value or "")


def _read_varint(data: bytes, start: int) -> tuple[int, int]:
    position = start
    result = 0
    shift = 0
    while position < len(data):
        byte = data[position]
        position += 1
        result += (byte & 0x7F) << shift
        shift += 7
        if byte < 0x80:
            return result, position
        if shift > 49:
            break
    return result, position


def parse_he_kv(kv: bytes, crc: bytes) -> dict[str, bytes]:
    """Parse the small key/value table written by HeSDK (pure function)."""

    if not isinstance(kv, bytes) or not isinstance(crc, bytes) or len(kv) < 8 or len(crc) < 8:
        return {}
    version = struct.unpack_from("<I", crc, 4)[0]
    if version >= 4 and len(crc) >= 36:
        size_a, size_b = struct.unpack_from("<II", crc, 28)
        size = size_a if size_a > 0 and 4 + size_a <= len(kv) else size_b
    else:
        size = struct.unpack_from("<I", kv, 0)[0]
    if not size:
        size = len(kv) - 4
    end = min(len(kv), 4 + size)
    position = 4
    _, position = _read_varint(kv, position)
    items: dict[str, bytes] = {}
    while position < end:
        key_len, position = _read_varint(kv, position)
        if key_len <= 0 or key_len > 300 or position + key_len > end:
            break
        key = kv[position:position + key_len].decode("utf-8", errors="replace")
        position += key_len
        value_len, position = _read_varint(kv, position)
        if position + value_len > end:
            break
        items[key] = kv[position:position + value_len]
        position += value_len
    return items


def kv_string(value: bytes | None) -> str:
    if not value:
        return ""
    length, position = _read_varint(value, 0)
    if length <= 0 or position + length > len(value):
        return ""
    return value[position:position + length].decode("utf-8", errors="replace")


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_char))]


def unprotect_dpapi(blob: bytes) -> bytes:
    """Decrypt a current-Windows-user DPAPI blob without a child process."""

    if os.name != "nt":
        raise SilverGachaError("仅支持在 Windows 上读取《白银之城》国服登录态。", "platform")
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DataBlob), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
        ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(_DataBlob),
    ]
    crypt32.CryptUnprotectData.restype = ctypes.c_int
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    buffer = ctypes.create_string_buffer(blob, len(blob))
    incoming = _DataBlob(len(blob), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
    outgoing = _DataBlob()
    if not crypt32.CryptUnprotectData(
        ctypes.byref(incoming), None, None, None, None, 0, ctypes.byref(outgoing),
    ):
        raise OSError(ctypes.get_last_error(), "CryptUnprotectData failed")
    try:
        return ctypes.string_at(outgoing.pbData, outgoing.cbData)
    finally:
        kernel32.LocalFree(outgoing.pbData)


def derive_session_key(key_material: bytes) -> tuple[bytes, bytes]:
    digest = hashlib.sha256(key_material).hexdigest().encode("ascii")
    return digest[:24], digest[24:40]


def decrypt_session_value(data_dir: Path, value: bytes) -> dict:
    try:
        encrypted = (data_dir / ".kv_mk.bin").read_bytes()
    except OSError as exc:
        raise SilverGachaError(
            "找不到 .kv_mk.bin，请先启动《白银之城》并登录一次。", "no_key", fatal=True
        ) from exc
    try:
        key, iv = derive_session_key(unprotect_dpapi(encrypted))
        cipher_text = base64.b64decode(kv_string(value), validate=True)
        decryptor = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
        padded = decryptor.update(cipher_text) + decryptor.finalize()
        unpadder = padding.PKCS7(128).unpadder()
        raw = unpadder.update(padded) + unpadder.finalize()
        result = json.loads(raw.decode("utf-8"))
        if not isinstance(result, dict):
            raise ValueError("session is not an object")
        return result
    except SilverGachaError:
        raise
    except Exception as exc:
        raise SilverGachaError(
            "读取本地登录态失败（可能登录数据损坏或已过期）。", "decrypt", fatal=True
        ) from exc


def _binding_candidates() -> list[Path]:
    paths: list[Path] = []
    configured = os.environ.get("SILVER_PALACE_GAME", "").strip().strip('"')
    if configured:
        paths.append(Path(configured))
    appdata = os.environ.get("APPDATA")
    if appdata:
        binding = Path(appdata) / "SilverPalaceLauncherCN" / "game_install_binding.conf.dat"
        try:
            # The binding file is one JSON document followed by a checksum line.
            payload = json.loads(binding.read_text(encoding="utf-8-sig").splitlines()[0])
            for item in payload if isinstance(payload, list) else [payload]:
                if isinstance(item, dict):
                    value = item.get("SilverPalacerPath") or item.get("gamePath") or item.get("path")
                    if value:
                        paths.append(Path(str(value)))
        except (OSError, ValueError, TypeError):
            pass
    for drive in ("C:/", "D:/", "E:/"):
        paths.extend([
            Path(drive) / "SilverPalaceLauncherCN" / "Silver Palace",
            Path(drive) / "SilverPalaceLauncherCN" / "Silver Palace",
            Path(drive) / "Silver Palace",
        ])
    return paths


def _candidate_bases(root: Path) -> list[Path]:
    bases = [root]
    if root.name.lower() in {"paks", "content"}:
        bases.extend([root.parent, root.parent.parent, root.parent.parent.parent])
    bases.extend([root / "SilverPalace", root / "Silver Palace"])
    return bases


def find_data_dir(root: Path) -> Path | None:
    seen: set[Path] = set()
    for base in _candidate_bases(root):
        for relative in (Path("Saved/HeSDK/Data"), Path("Saved/HeSDKGlobal/Data")):
            data_dir = base / relative
            if data_dir in seen:
                continue
            seen.add(data_dir)
            if (data_dir / "HeSDK").is_file() and (data_dir / "HeSDK.crc").is_file():
                return data_dir
    return None


def discover_game_roots() -> list[tuple[Path, Path]]:
    found: list[tuple[Path, Path]] = []
    seen: set[Path] = set()
    for candidate in _binding_candidates():
        try:
            root = candidate.expanduser().resolve()
            data_dir = find_data_dir(root)
        except OSError:
            continue
        if data_dir and data_dir not in seen:
            seen.add(data_dir)
            found.append((root, data_dir))
    return found


def read_device_udid() -> str:
    keys = (
        (winreg.HKEY_LOCAL_MACHINE, r"Software\Happyelements\SilverPalaceLauncherCN"),
        (winreg.HKEY_LOCAL_MACHINE, r"Software\WOW6432Node\Happyelements\SilverPalaceLauncherCN"),
        (winreg.HKEY_CURRENT_USER, r"Software\Happyelements\SilverPalaceLauncherCN"),
    )
    for hive, key_path in keys:
        try:
            with winreg.OpenKey(hive, key_path) as key:
                value, _ = winreg.QueryValueEx(key, "DeviceUDID")
                if value:
                    return str(value).strip()
        except OSError:
            continue
    return ""


def load_session(roots: Iterable[Path] | None = None) -> LoginSession:
    locations: list[tuple[Path, Path]] = []
    if roots:
        for root in roots:
            data_dir = find_data_dir(Path(root))
            if data_dir:
                locations.append((Path(root), data_dir))
    else:
        locations = discover_game_roots()
    if not locations:
        raise SilverGachaError(
            "未找到《白银之城》国服客户端或游戏登录数据。请先启动游戏并登录一次。", "not_found"
        )
    root, data_dir = locations[0]
    try:
        kv = (data_dir / "HeSDK").read_bytes()
        crc = (data_dir / "HeSDK.crc").read_bytes()
    except OSError as exc:
        raise SilverGachaError(
            "读取本地登录态失败（可能登录数据损坏或已过期）。", "read", fatal=True
        ) from exc
    items = parse_he_kv(kv, crc)
    one_key = items.get("HeSDKAccount.HeSDKUserInfo_onekey")
    if not one_key:
        raise SilverGachaError("本地没有 HeSDK 登录会话，请先启动游戏并登录一次。", "no_login", fatal=True)
    user = decrypt_session_value(data_dir, one_key)
    channel_token = str(user.get("ChannelToken") or "")
    hei_token = str(user.get("HeiToken") or "")
    if not channel_token or not hei_token:
        raise SilverGachaError("本地登录会话缺少令牌，请重新启动游戏登录。", "no_login", fatal=True)
    udid = read_device_udid()
    if not udid:
        raise SilverGachaError("读不到启动器的 DeviceUDID（注册表 SilverPalaceLauncherCN）。", "no_device")
    server_id = kv_string(items.get("HeSDKUserInfo.HeSDKGameServerId")) or str(user.get("ServerId") or "")
    role_id = kv_string(items.get("HeSDKUserInfo.HeSDKGameRoleId"))
    user_id = kv_string(items.get("HeSDKUserInfo.HeSDKGameUserId")) or str(user.get("SdkUid") or "")
    if not server_id or not role_id or not user_id:
        raise SilverGachaError("本地登录数据里缺少角色/区服信息，请进入游戏后再试。", "no_role", fatal=True)
    return LoginSession(
        server_id=server_id, role_id=role_id, user_id=user_id,
        channel_name=str(user.get("ChannelName") or "mobile"),
        game_version=kv_string(items.get("HeSDKMetaInfo.LastVersion")) or "1.0.0.0",
        nickname=str(user.get("Nickname") or ""), udid=udid,
        root=root, data_dir=data_dir, channel_token=channel_token, hei_token=hei_token,
    )


def _random_hex(size: int) -> str:
    return os.urandom(size).hex()


def build_authorize_request(session: LoginSession) -> tuple[str, dict[str, str], bytes]:
    ephemeral = ec.generate_private_key(ec.SECP256R1())
    public_raw = ephemeral.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    server_der = base64.b64decode(_SDK_SERVER_PUBLIC_KEY)
    server_key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), server_der[-65:])
    shared = ephemeral.exchange(ec.ECDH(), server_key)
    key = hashlib.sha256(shared).digest()
    public_b64 = base64.b64encode(_P256_SPKI_PREFIX + public_raw).decode("ascii")
    body = {
        "channelToken": session.channel_token, "heiToken": session.hei_token,
        "udid": session.udid, "channelName": session.channel_name or "email",
    }
    nonce = os.urandom(12)
    encrypted = AESGCM(key).encrypt(nonce, json.dumps(body, ensure_ascii=False).encode("utf-8"), None)
    headers = {
        "Content-Type": "application/json", "Accept": "application/json",
        "Lys-Service": "app", "Lys-Client-Pub": public_b64,
        "lys-request-base64encoded": "true", "sdk-udid": session.udid,
        "sdk-appid": "silver", "sdk-channelname": session.channel_name or "mobile",
        "sdk-gameversion": session.game_version, "sdk-platform": "windows",
        "Lys-TraceId": _random_hex(16), "Lys-DcAppId": SDK_DC_APP_ID,
        "Lys-SessionId": _random_hex(16).upper(), "Lys-PageSource": "login",
    }
    return base64.b64encode(nonce + encrypted).decode("ascii"), headers, key


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _http_request(
    url: str, *, headers: dict[str, str] | None = None, data: bytes | None = None,
    timeout: float = 30, opener=None,
) -> tuple[int, dict[str, str], bytes]:
    request = urllib.request.Request(url, data=data, headers=headers or {})
    try:
        with (opener or urllib.request.build_opener()).open(request, timeout=timeout) as response:
            return response.status, {k.lower(): v for k, v in response.headers.items()}, response.read()
    except urllib.error.HTTPError as exc:
        body = exc.read() if hasattr(exc, "read") else b""
        return exc.code, {k.lower(): v for k, v in (exc.headers or {}).items()}, body
    except (urllib.error.URLError, TimeoutError, OSError):
        return 0, {}, b""


def authorize(session: LoginSession) -> str:
    payload, headers, key = build_authorize_request(session)
    status, _, body = _http_request(
        SDK_AUTHORIZE_URL, headers=headers, data=payload.encode("ascii"), timeout=20
    )
    if status == 0:
        raise SilverGachaError("无法连接 HeSDK 登录服务，请检查网络连接。", "network")
    try:
        outer = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise SilverGachaError(
            f"HeSDK 返回异常（HTTP {status}），请稍后重试。", "api"
        ) from exc
    if not isinstance(outer, dict) or int(outer.get("code") or 0) != 0:
        raise SilverGachaError("登录态验证失败，请重新启动游戏并登录后再试。", "auth", fatal=True)
    try:
        raw = base64.b64decode(str(outer.get("data") or ""), validate=True)
        if len(raw) < 28:
            raise ValueError("response too short")
        plain = AESGCM(key).decrypt(raw[:12], raw[12:], None)
        data = json.loads(plain.decode("utf-8"))
    except Exception as exc:
        raise SilverGachaError("无法解密 HeSDK 登录响应，请稍后重试。", "api") from exc
    ticket = str(data.get("ticket") or "") if isinstance(data, dict) else ""
    if not ticket:
        raise SilverGachaError("HeSDK 未返回 ticket，请重新登录游戏后再试。", "auth", fatal=True)
    return ticket


def build_redirect_url(session: LoginSession, ticket: str, pool_id: str, timestamp: int) -> str:
    params = {
        "inapp": "1", "lang": "c_zh", "packtype": "release", "pool_id": str(pool_id),
        "region": "cn", "role_id": session.role_id, "ticket": ticket, "timeoffset": "28800",
        "timestamp": str(timestamp), "udid": session.udid,
        "user_id": session.user_id, "world_id": session.server_id,
    }
    formatted = "&".join(f"{name}={urllib.parse.quote(str(value), safe='')}" for name, value in params.items())
    signature = hashlib.md5((formatted + _GACHA_SIGNING_KEY).encode("utf-8")).hexdigest()
    return f"https://{GACHA_HOST}/gacha/redirect?{formatted}&sign={signature}"


def get_pool_token(session: LoginSession, ticket: str, pool_id: str, timestamp: int | None = None) -> str:
    url = build_redirect_url(session, ticket, pool_id, timestamp or int(time.time()))
    status, headers, body = _http_request(url, timeout=30)
    if status == 0:
        raise SilverGachaError("无法连接破幕记录服务，请检查网络连接。", "network")
    text = body.decode("utf-8", errors="replace")
    if headers.get("content-type", "").lower().startswith("application/json"):
        raise SilverGachaError("破幕记录服务返回错误，请重新启动游戏登录后再试。", "auth", fatal=True)
    match = re.search(r'GACHA_ACCESS_TOKEN\s*=\s*"([^"]*)"', text)
    if not match or not match.group(1):
        raise SilverGachaError("获取破幕记录令牌失败，请在游戏内打开一次「破幕记录」后重试。", "auth", fatal=True)
    return match.group(1)


def _retry_after_ms(headers: dict[str, str]) -> int:
    value = headers.get("retry-after")
    if not value:
        return 0
    try:
        seconds = float(value)
        return int(min(max(seconds * 1000, 0), 30000))
    except ValueError:
        return 0


def _raise_if_cancelled(should_cancel: Callable[[], bool] | None) -> None:
    if should_cancel is not None and should_cancel():
        raise SilverGachaError("同步已取消。", "cancelled", fatal=True)


def fetch_page(
    token: str, page: int, cursor: str, *, opener=None,
    sleep: Callable[[float], None] = time.sleep, rng: random.Random | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> dict:
    query = urllib.parse.urlencode({"page": page, "cursor": cursor, "t": int(time.time() * 1000)})
    url = f"https://{GACHA_HOST}{GACHA_LIST_PATH}?{query}"
    rng = rng or random.Random()
    for attempt in range(5):
        _raise_if_cancelled(should_cancel)
        if attempt == 0:
            sleep(0.2 + rng.random() * 0.15)
        status, headers, body = _http_request(
            url, headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            timeout=30, opener=opener,
        )
        _raise_if_cancelled(should_cancel)
        if status == 0:
            raise SilverGachaError("拉取破幕记录失败，请检查网络连接。", "network")
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            payload = None
        busy = status == 429 or (
            isinstance(payload, dict)
            and (int(payload.get("code") or 0) == -7429 or str(payload.get("desc") or payload.get("message") or "").lower() == "network_busy")
        )
        if busy:
            if attempt < 4:
                delay_ms = min(max(1500 * (2 ** attempt) + rng.randint(0, 349), _retry_after_ms(headers)), 30000)
                sleep(delay_ms / 1000)
                continue
            raise SilverGachaError("破幕记录服务繁忙，请稍后再试。", "busy")
        if not isinstance(payload, dict):
            raise SilverGachaError(f"破幕记录接口返回异常（HTTP {status}），请稍后重试。", "api")
        if int(payload.get("code") or 0) != 0:
            raise SilverGachaError("破幕记录读取失败，请稍后重试。", "api")
        return payload
    raise SilverGachaError("破幕记录服务繁忙，请稍后再试。", "busy")


def fetch_pool(
    session: LoginSession, pool_id: str, *, progress: Callable[[str], None] | None = None,
    sleep: Callable[[float], None] = time.sleep, rng: random.Random | None = None, opener=None,
    should_cancel: Callable[[], bool] | None = None,
) -> list[dict]:
    definition = gacha_analysis.POOL_DEFS.get(pool_id)
    name = definition["name"] if definition else str(pool_id)
    _raise_if_cancelled(should_cancel)
    ticket = authorize(session)
    _raise_if_cancelled(should_cancel)
    token = get_pool_token(session, ticket, pool_id)
    _raise_if_cancelled(should_cancel)
    rows: list[dict] = []
    seen_cursors: set[str] = set()
    page = 1
    cursor = ""
    while True:
        payload = fetch_page(
            token, page, cursor, opener=opener, sleep=sleep, rng=rng,
            should_cancel=should_cancel,
        )
        _raise_if_cancelled(should_cancel)
        data = payload.get("data")
        if not isinstance(data, dict) or not isinstance(data.get("log_data"), list):
            raise SilverGachaError("记录分页格式异常，请稍后重试。", "api")
        got = data["log_data"]
        for row in got:
            if not isinstance(row, dict):
                raise SilverGachaError("官方记录星级异常，请稍后重试。", "api")
            try:
                level = int(row.get("level"))
            except (TypeError, ValueError) as exc:
                raise SilverGachaError("官方记录星级异常，请稍后重试。", "api") from exc
            if level not in gacha_analysis.LEVEL_RARITY:
                raise SilverGachaError("官方记录星级异常，请稍后重试。", "api")
            rows.append({
                "pool_id": str(pool_id), "pool_name": str(row.get("pool_type_name") or ""),
                "name": str(row.get("item_name") or ""),
                "item_type": str(row.get("item_type_name") or ""),
                "time": str(row.get("date") or ""), "level": level,
            })
        next_cursor = data.get("next_cursor")
        if not got and (page > 1 or next_cursor not in (None, "", 0)):
            raise SilverGachaError("破幕记录分页意外中断，请稍后重试。", "api")
        if next_cursor in (None, "", 0):
            break
        next_text = str(next_cursor)
        if next_text in seen_cursors:
            raise SilverGachaError("破幕记录分页游标重复，请稍后重试。", "api")
        seen_cursors.add(next_text)
        cursor = next_text
        page += 1
        if page > MAX_PAGES:
            raise SilverGachaError("破幕记录页数异常，请稍后重试。", "api")
        if progress:
            progress(f"正在读取「{name}」破幕记录 · 第 {page} 页")
        sleep(0.05)
    return rows


def sync_all(
    session: LoginSession | None = None, *, progress: Callable[[str], None] | None = None,
    sleep: Callable[[float], None] = time.sleep, rng: random.Random | None = None, opener=None,
    should_cancel: Callable[[], bool] | None = None,
) -> SyncResult:
    """Fetch all known pools. One failed pool keeps the others' result."""

    session = session or load_session()
    try:
        by_pool: dict[str, list[dict]] = {}
        errors: list[dict] = []
        for pool_id in gacha_analysis.POOL_ORDER:
            _raise_if_cancelled(should_cancel)
            name = gacha_analysis.POOL_DEFS[pool_id]["name"]
            if progress:
                progress(f"正在读取「{name}」破幕记录…")
            try:
                raw_newest_first = fetch_pool(
                    session, pool_id, progress=progress, sleep=sleep, rng=rng, opener=opener,
                    should_cancel=should_cancel,
                )
                previous = None
                for raw in raw_newest_first:
                    instant = gacha_analysis.parse_time(raw["time"])
                    if previous is not None and instant > previous:
                        raise SilverGachaError("官方记录时间顺序异常，请稍后重试。", "api")
                    previous = instant
                by_pool[pool_id] = list(reversed(raw_newest_first))
            except SilverGachaError as exc:
                if exc.code == "cancelled":
                    raise
                errors.append({"pool_id": pool_id, "pool_name": name, "message": str(exc), "code": exc.code})
                if exc.fatal:
                    break
        # NekoGame uses the in-game role id as the account key, and so do we.
        uid = str(session.role_id)
        records = normalise_official(uid, by_pool)
        return SyncResult(uid=uid, records=records, errors=errors, fetched=len(records))
    finally:
        session.wipe()


def normalise_official(uid: str, pools: dict[str, list[dict]]) -> list[dict]:
    """Normalise chronological per-pool rows and assign stable IDs.

    Kept separate from ``sync_all`` so the transformation can be tested
    without network or a live game login.
    """

    combined: list[dict] = []
    for pool_id in gacha_analysis.POOL_ORDER:
        rows = pools.get(pool_id) or []
        if rows:
            combined.extend(gacha_analysis.normalise_records(uid, rows))
    combined.sort(key=gacha_analysis.record_order_key)
    return gacha_analysis.finalise_ids(uid, combined)
