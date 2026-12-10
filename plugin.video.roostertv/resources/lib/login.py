# -*- coding: utf-8 -*-
"""Sign in with a short code and a QR picture.

The add-on asks the backend for a code. The user opens the link on a phone,
signs in there and approves the code. The add-on then gets the account session.
No password is typed on the TV.
"""

import os
import struct
import sys
import time
import zlib

import xbmc
import xbmcgui

from resources.lib import nuvio
from resources.lib.nuvio import NuvioError

SIGN_IN_LINK = 'https://roostertv-app.nolanslab.cc/tv-login'
WAIT_SECONDS = 300


def _backend_url():
    return nuvio.setting('backend_url', nuvio.DEFAULT_BACKEND_URL).rstrip('/')


def _key():
    return nuvio.setting('publishable_key', nuvio.DEFAULT_PUBLISHABLE_KEY)


def _rpc(name, payload):
    return nuvio.fetch(_backend_url() + '/rest/v1/rpc/' + name,
                       headers={'apikey': _key()}, data=payload, timeout=30)


def _first(answer):
    if isinstance(answer, list):
        return answer[0] if answer else {}
    return answer if isinstance(answer, dict) else {}


def start():
    nonce = os.urandom(16).hex()
    answer = _rpc('start_device_login_session', {
        'p_device_nonce': nonce,
        'p_redirect_base_url': SIGN_IN_LINK,
        'p_device_name': 'Kodi',
        'p_device_type': 'tv',
    })
    row = _first(answer)
    if not row.get('device_code') or not row.get('user_code'):
        raise NuvioError('The backend did not send a sign-in code. Try again.')
    row['device_nonce'] = nonce
    return row


def poll(code, nonce):
    row = _first(_rpc('poll_tv_login_session', {
        'p_code': code,
        'p_device_nonce': nonce,
    }))
    return row.get('status') or ''


def exchange(code, nonce):
    answer = nuvio.fetch(_backend_url() + '/functions/v1/tv-logins-exchange',
                         headers={'apikey': _key()},
                         data={'code': code, 'device_nonce': nonce},
                         timeout=30)
    if not isinstance(answer, dict) or not answer.get('access_token'):
        raise NuvioError('The sign-in did not return a session. Try the code again.')
    nuvio._write_json(nuvio.profile_path('session.json'), {
        'access_token': answer['access_token'],
        'refresh_token': answer.get('refresh_token') or '',
        'expires_at': time.time() + int(answer.get('expires_in') or 3600),
    })
    return True


def _picture(matrix, path, scale, color=(0, 0, 0), paper=(255, 255, 255)):
    size = len(matrix)
    width = size * scale
    raw = bytearray()
    for row in matrix:
        line = bytearray()
        for value in row:
            line.extend(bytes(color if value else paper) * scale)
        for _ in range(scale):
            raw.extend(b'\x00' + line)

    def chunk(tag, data):
        return (struct.pack('>I', len(data)) + tag + data +
                struct.pack('>I', zlib.crc32(tag + data) & 0xffffffff))

    blob = b'\x89PNG\r\n\x1a\n'
    blob += chunk(b'IHDR', struct.pack('>IIBBBBB', width, width, 8, 2, 0, 0, 0))
    blob += chunk(b'IDAT', zlib.compress(bytes(raw), 9))
    blob += chunk(b'IEND', b'')
    with open(path, 'wb') as handle:
        handle.write(blob)
    return path


def qr_picture(link):
    lib = os.path.join(nuvio.ADDON.getAddonInfo('path'), 'resources', 'lib')
    if lib not in sys.path:
        sys.path.insert(0, lib)
    import qrcode
    code = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, border=2)
    code.add_data(link)
    code.make(fit=True)
    return _picture(code.get_matrix(), nuvio.profile_path('login_qr.png'), 14)


def _background():
    return _picture([[True] * 8 for _ in range(8)],
                    nuvio.profile_path('login_bg.png'), 1,
                    color=(12, 12, 12), paper=(12, 12, 12))


class QrWindow(xbmcgui.WindowXMLDialog):
    def __init__(self, xml, path):
        self.picture = ''
        self.background = ''
        self.code = ''
        self.link = ''
        self.cancelled = False
        self.ready = False
        super(QrWindow, self).__init__(xml, path)

    def onInit(self):
        try:
            self.getControl(0).setImage(self.background)
            if self.picture:
                self.getControl(1).setImage(self.picture)
            self.getControl(2).setLabel('Code: %s' % self.code)
            self.getControl(3).setLabel(self.link)
            self.getControl(4).setLabel('Waiting for approval on your phone. Press Back to cancel.')
        except Exception:
            pass
        self.ready = True

    def onAction(self, action):
        if action.getId() in (9, 10, 92):
            self.cancelled = True
            self.close()


def _show_window(code, link, picture):
    try:
        window = QrWindow('roostertv_qr.xml', nuvio.ADDON.getAddonInfo('path'))
    except Exception:
        return None
    window.code = code
    window.link = link
    window.picture = picture or ''
    window.background = _background()
    try:
        window.show()
    except Exception:
        return None
    for _ in range(15):
        if window.ready:
            return window
        xbmc.sleep(100)
    try:
        window.close()
    except Exception:
        pass
    return None


def sign_in():
    session = start()
    code = str(session.get('user_code') or '')
    link = str(session.get('verification_uri_complete') or (SIGN_IN_LINK + '?code=' + code))
    try:
        picture = qr_picture(link)
    except Exception:
        picture = ''
    window = _show_window(code, SIGN_IN_LINK, picture)
    if window is None:
        xbmcgui.Dialog().ok('Sign in', 'Code: %s' % code, SIGN_IN_LINK)
    deadline = time.time() + WAIT_SECONDS
    status = 'pending'
    while time.time() < deadline:
        if window is not None and window.cancelled:
            break
        try:
            status = poll(session['device_code'], session['device_nonce'])
        except NuvioError:
            status = 'pending'
        if status in ('approved', 'expired', 'denied'):
            break
        xbmc.sleep(3000)
    cancelled = window is not None and window.cancelled
    if window is not None:
        try:
            window.close()
        except Exception:
            pass
    if cancelled:
        raise NuvioError('Sign-in cancelled.')
    if status != 'approved':
        raise NuvioError('The sign-in code expired. Try again.')
    return exchange(session['device_code'], session['device_nonce'])
