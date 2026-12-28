"""Account controls restricted to the configured profile and RoosterTV endpoints."""
import base64
import json
import os
import re
import urllib.request
import uuid

import xbmcgui
import xbmcvfs

from resources.lib import nuvio

SITE = 'https://roostertv.app'
ACCOUNT_API = 'https://api.roostertv.app'
LIMIT = 1572864


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Profile:
    def __init__(self, backend):
        self.backend = backend
        self.id = backend.profile_id()
        if not backend.ready() or str(self.id) != str(backend.profile):
            raise nuvio.NuvioError('Sign in and select a valid profile first.')
        self.path = '/profiles/%d' % self.id

    def request(self, route, method='GET', data=None, content_type='application/json'):
        session = json.dumps({'access_token': self.backend.token()}).encode()
        value = base64.urlsafe_b64encode(session).decode().rstrip('=')
        if isinstance(data, dict):
            data = json.dumps(data).encode()
        req = urllib.request.Request(ACCOUNT_API + '/api/account' + route, data=data, method=method, headers={
            'Content-Type': content_type, 'Cookie': 'rooster_site_session=' + value,
            'User-Agent': nuvio.user_agent(), 'Cache-Control': 'no-store'})
        try:
            with urllib.request.build_opener(NoRedirect()).open(req, timeout=25) as response:
                return json.load(response)
        except Exception as exc:
            if route.endswith('/pin') and getattr(exc, 'code', 0) == 400:
                raise nuvio.NuvioError('Check the current PIN and enter four digits.')
            raise nuvio.NuvioError('Could not sync this profile. Check the connection and sign in again.')

    def row(self):
        rows = self.request('/profiles')['profiles']
        for row in rows:
            if row['profileIndex'] == self.id:
                return row
        raise nuvio.NuvioError('The selected profile is missing. Check Settings.')

    def upload(self, path):
        suffix = os.path.splitext(path)[1].lower()
        mime = {'.jpg': 'jpeg', '.jpeg': 'jpeg', '.png': 'png', '.gif': 'gif', '.webp': 'webp'}.get(suffix)
        if not mime:
            raise nuvio.NuvioError('Choose a JPEG, PNG, GIF or WebP file.')
        handle = xbmcvfs.File(path)
        try:
            if not 0 < handle.size() <= LIMIT:
                raise nuvio.NuvioError('Choose a photo up to 1.5 MB.')
            image = bytes(handle.readBytes(LIMIT + 1))
        finally:
            handle.close()
        if not 0 < len(image) <= LIMIT:
            raise nuvio.NuvioError('Cannot read that photo. Choose a smaller file.')
        boundary = uuid.uuid4().hex
        header = ('--%s\r\nContent-Disposition: form-data; name="avatar"; filename="icon%s"\r\n'
                  'Content-Type: image/%s\r\n\r\n' % (boundary, suffix, mime)).encode()
        self.request(self.path + '/avatar', 'POST', header + image + ('\r\n--%s--\r\n' % boundary).encode(),
                     'multipart/form-data; boundary=' + boundary)

    def edit(self):
        dialog = xbmcgui.Dialog()
        row = self.row()
        options = ['Change name', 'Choose icon', 'Upload photo', 'Remove icon', 'Change PIN' if row['pinEnabled'] else 'Set PIN']
        if row['pinEnabled']:
            options.append('Remove PIN')
        choice = dialog.select('Profile Settings · ' + row['name'], options)
        if choice < 0:
            return
        if choice == 0:
            name = dialog.input('Profile name', defaultt=row['name']).strip()
            if not name:
                return
            if len(name) > 32:
                raise nuvio.NuvioError('Use 32 characters or fewer.')
            self.request(self.path, 'PATCH', {'name': name})
        elif choice == 1:
            avatars = self.request('/avatars')['avatars']
            labels = []
            for avatar in avatars:
                item = xbmcgui.ListItem(label=avatar['displayName'], offscreen=True)
                image = avatar['url']
                if image.startswith('/'):
                    image = SITE + image
                item.setArt({'thumb': image, 'icon': image})
                labels.append(item)
            current = next((i for i, icon in enumerate(avatars) if icon['id'] == row.get('avatarId')), -1)
            selected = dialog.select('Choose profile icon', labels, preselect=current, useDetails=True)
            if selected < 0:
                return
            self.request(self.path, 'PATCH', {'avatarId': avatars[selected]['id']})
        elif choice == 2:
            path = dialog.browse(2, 'Choose photo · up to 1.5 MB', 'pictures', '.jpg|.jpeg|.png|.gif|.webp', True)
            if not path:
                return
            self.upload(path)
        elif choice == 3:
            self.request(self.path, 'PATCH', {'removeAvatar': True})
        else:
            values = {}
            def pin(label):
                return dialog.input(label, type=xbmcgui.INPUT_ALPHANUM, option=xbmcgui.ALPHANUM_HIDE_INPUT)
            if row['pinEnabled']:
                values['currentPin'] = pin('Current PIN')
                if not values['currentPin']:
                    return
            if choice == 4:
                values['pin'] = pin('New four-digit PIN')
                if not values['pin']:
                    return
                if not re.fullmatch('[0-9]{4}', values['pin']) or pin('Confirm new PIN') != values['pin']:
                    raise nuvio.NuvioError('Enter the same four digits twice.')
            self.request(self.path + '/pin', 'PUT' if choice == 4 else 'DELETE', values)
        dialog.notification('RoosterTV', 'Profile saved.')
