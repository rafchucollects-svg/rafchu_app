"""Resolve the store's TCGGO key or run one-time, local macOS Keychain setup."""

import ctypes as c
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, HTTPServer
import secrets
import sys
import time
from urllib.parse import parse_qs

from brand_settings import env, managed_workspace


SERVICE = b'com.iida.register.tcggo.rapidapi' if managed_workspace() == 'iida' else b'com.rafchu.register.tcggo.rapidapi'
ACCOUNT = b'Iida Register' if managed_workspace() == 'iida' else b'Rafchu Register'
NOT_FOUND = -25300
DUPLICATE = -25299


def _check(status):
    if status:
        raise OSError(f'macOS Keychain returned status {status}')


@lru_cache(maxsize=1)
def _frameworks():
    security = c.CDLL('/System/Library/Frameworks/Security.framework/Security')
    core = c.CDLL('/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation')
    name_args = [c.c_void_p, c.c_uint32, c.c_char_p, c.c_uint32, c.c_char_p]
    security.SecKeychainFindGenericPassword.argtypes = name_args + [
        c.POINTER(c.c_uint32), c.POINTER(c.c_void_p), c.POINTER(c.c_void_p)]
    security.SecKeychainAddGenericPassword.argtypes = name_args + [
        c.c_uint32, c.c_char_p, c.POINTER(c.c_void_p)]
    security.SecKeychainItemModifyAttributesAndData.argtypes = [
        c.c_void_p, c.c_void_p, c.c_uint32, c.c_char_p]
    security.SecKeychainItemFreeContent.argtypes = [c.c_void_p, c.c_void_p]
    security.SecKeychainSetUserInteractionAllowed.argtypes = [c.c_bool]
    core.CFRelease.argtypes = [c.c_void_p]
    core.CFRelease.restype = None
    # A service request must never block on a desktop password prompt.
    _check(security.SecKeychainSetUserInteractionAllowed(False))
    return security, core


def _item_args():
    return None, len(SERVICE), SERVICE, len(ACCOUNT), ACCOUNT


def _read_keychain():
    security, _ = _frameworks()
    size, data = c.c_uint32(), c.c_void_p()
    status = security.SecKeychainFindGenericPassword(*_item_args(), c.byref(size), c.byref(data), None)
    if status == NOT_FOUND:
        return ''
    _check(status)
    try:
        return c.string_at(data, size.value).decode('ascii')
    finally:
        security.SecKeychainItemFreeContent(None, data)


def rapidapi_key():
    value = env('RAPIDAPI_KEY')
    if value is not None:
        return value.strip()
    if sys.platform == 'darwin':
        try:
            return _read_keychain()
        except (OSError, UnicodeError):
            return ''
    return ''


def _save_key(key):
    security, core = _frameworks()
    data = key.encode('ascii')
    status = security.SecKeychainAddGenericPassword(*_item_args(), len(data), data, None)
    if status == DUPLICATE:
        item = c.c_void_p()
        _check(security.SecKeychainFindGenericPassword(*_item_args(), None, None, c.byref(item)))
        try:
            status = security.SecKeychainItemModifyAttributesAndData(item, None, len(data), data)
        finally:
            core.CFRelease(item)
    _check(status)
    if not secrets.compare_digest(_read_keychain(), key):
        raise OSError('macOS Keychain could not verify the saved item')


FORM = b"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Rafchu Register | Connect TCGGO</title>
<h1>Connect TCGGO to Rafchu Register</h1>
<p>Rafchu Register will save this app's RapidAPI key in your macOS Keychain.</p>
<form method="post" autocomplete="off"><input type="hidden" name="nonce" value="SETUP_NONCE">
<label>RapidAPI app key
<input name="key" type="password" autocomplete="off" spellcheck="false" required maxlength="512"></label>
<button>Save to Keychain</button></form></html>"""


class SetupServer(HTTPServer):
    def __init__(self, save):
        super().__init__(('127.0.0.1', 0), SetupHandler)
        self.path = '/' + secrets.token_urlsafe(32)
        self.nonce = secrets.token_urlsafe(32)
        self.host = f'127.0.0.1:{self.server_port}'
        self.origin = 'http://' + self.host
        self.saved = False
        self.save = save
        self.timeout = 2

    def get_request(self):
        sock, address = super().get_request()
        sock.settimeout(4)
        return sock, address


class SetupHandler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def _reply(self, status, body=b'', html=False):
        self.send_response(status)
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Referrer-Policy', 'same-origin')
        self.send_header('Content-Security-Policy',
                         "default-src 'none'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
        self.send_header('Content-Type', ('text/html' if html else 'text/plain') + '; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _valid_path(self):
        return (self.headers.get_all('Host') == [self.server.host] and self.path == self.server.path
                and not self.server.saved)

    def do_GET(self):
        if self._valid_path():
            self._reply(200, FORM.replace(b'SETUP_NONCE', self.server.nonce.encode('ascii')), html=True)
        else:
            self._reply(404)

    def do_POST(self):
        origin = self.headers.get_all('Origin')
        # Some browser privacy settings hide Origin on native form submissions.
        # Only a browser-confirmed same-origin navigation with our nonce may use this path.
        local_origin = (origin == [self.server.origin] or
                        (origin == ['null'] and self.headers.get_all('Sec-Fetch-Site') == ['same-origin']))
        if not self._valid_path():
            self._reply(403, b'This setup link is unavailable. Open the current setup URL.')
            return
        if not local_origin:
            self._reply(403, b'Open the setup URL directly in this browser before saving the key.')
            return
        if self.headers.get_content_type() != 'application/x-www-form-urlencoded':
            self._reply(415)
            return
        length = self.headers.get('Content-Length', '')
        if not length.isascii() or not length.isdigit() or len(length) > 4 or not 0 < int(length) <= 2048:
            self._reply(400)
            return
        try:
            body = self.rfile.read(int(length))
            if len(body) != int(length):
                raise ValueError('Incomplete body')
            values = parse_qs(body.decode('ascii'), strict_parsing=True, max_num_fields=2)
            if values.get('nonce') != [self.server.nonce]:
                self._reply(403, b'Reload this setup page and submit its form again.')
                return
            key, = values['key']
            if not 16 <= len(key) <= 512 or any(not 33 <= ord(ch) <= 126 for ch in key):
                raise ValueError('Invalid key')
        except (ValueError, KeyError):
            self._reply(400, b'Enter a RapidAPI app key and try again.')
            return
        try:
            self.server.save(key)
        except OSError:
            self._reply(503, b'Could not save to the macOS Keychain. Check that the login keychain is unlocked and retry.')
            return
        self.server.saved = True
        self._reply(200, b'Rafchu Register saved the RapidAPI key to your macOS Keychain. You can close this tab.')


def main():
    if sys.platform != 'darwin':
        raise SystemExit('Set RAFCHU_REGISTER_RAPIDAPI_KEY in the server environment on this platform.')
    with SetupServer(_save_key) as server:
        print('Open this one-time setup page within 10 minutes:', flush=True)
        print(server.origin + server.path, flush=True)
        deadline = time.monotonic() + 600
        while not server.saved and time.monotonic() < deadline:
            server.handle_request()
        if not server.saved:
            raise SystemExit('The setup link expired.')
        print('Saved and verified the TCGGO app key in macOS Keychain.', flush=True)


if __name__ == '__main__':
    main()
