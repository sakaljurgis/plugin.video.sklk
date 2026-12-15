# -*- coding: utf-8 -*-
# Background service: reports playback of this add-on's files to the server
# (POST <server>/api/state/<file id>), which keeps watched state and resume points
# for every app (e.g. the SKLK TV app); listings come back with that state.
# (Kodi's own earlier history: see history.py.)
# It also tells the Up Next add-on (service.upnext) which episode comes next, so
# near the end of an episode a popup offers to play it.

import base64
import json
import os
import re
import time
import urllib.request
from urllib.parse import urlencode

import xbmc
import xbmcaddon
import xbmcgui

ADDON_ID = xbmcaddon.Addon().getAddonInfo('id')
FILE_ID = re.compile(r'all/play/(\d+)')
REPORT_EVERY = 30  # seconds, while playing
REPORT_TIMEOUT = 10  # seconds
CLIENT = 'kodi'
# home window property, set (to the time it started) while the last report of a
# playback is on its way, see wait_for_report()
REPORTING = ADDON_ID + '.reporting'
REPORT_WAIT = 3  # seconds, the most a listing waits for it
# Up Next's "Watch now" starts the next episode within this after the playing
# one stopped (seconds)
UP_NEXT_SWITCH = 60
# the position is known up to a second late, and Up Next checks every second
UP_NEXT_MARGIN = 5
# Kodi also "ends" a stream that broke off (e.g. resumed after a long pause,
# when the connection had timed out): before this share of the file an end
# counts as a stop where it was (the server's watched ratio)
END_RATIO = 0.9


def log(message, level=xbmc.LOGINFO):
    xbmc.log('[{0} service] {1}'.format(ADDON_ID, message), level)


def server_url():
    """The server setting (see main.py), read each time since it may change."""
    return re.sub(r'/api$', '', xbmcaddon.Addon().getSetting('api_url').strip().rstrip('/'))


def report(file_id, position, duration, event, at=None):
    """
    Positions in seconds; at (ms since epoch) only for late reports.
    True if the server got it (an answer that it doesn't know the file counts too).
    """
    if not server_url():
        return False
    payload = {'position': position, 'event': event, 'client': CLIENT}
    if duration:
        payload['duration'] = duration
    if at:
        payload['at'] = at
    request = urllib.request.Request(
        server_url() + '/api/state/' + str(file_id),
        data=json.dumps(payload).encode('utf-8'),
        headers={'Content-Type': 'application/json', 'Authorization': xbmcaddon.Addon().getSetting('auth_key')},
        method='POST',
    )
    try:
        with urllib.request.urlopen(request, timeout=REPORT_TIMEOUT) as response:
            response.read()
        return True
    except Exception as e:
        log('report failed: {0}'.format(e), xbmc.LOGWARNING)
        return False


def get_json(path, timeout=REPORT_TIMEOUT):
    """GET <server><path>; errors come back as {"notification": ...}."""
    request = urllib.request.Request(
        server_url() + path,
        headers={'Authorization': xbmcaddon.Addon().getSetting('auth_key')},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode('utf-8'))


def up_next_episode(episode):
    """
    An episode of the server's GET /api/all/next/<file id> as Up Next takes it
    (all keys are required), see https://github.com/im85288/service.upnext/wiki/Integration
    """
    thumb = episode.get('thumb', '')  # the season's poster
    fanart = episode.get('fanart', '')  # the show's backdrop
    return {
        # file ids: Up Next shows nothing when current and next have the same id
        'episodeid': episode['fileId'],
        'tvshowid': episode['titleId'],
        # no episode names, the file name tells the release
        'title': os.path.splitext(episode['fileName'])[0],
        'art': {
            # the popup's picture is 16:9
            'thumb': fanart or thumb,
            'tvshow.fanart': fanart,
            'tvshow.landscape': fanart,
            'tvshow.poster': thumb,
            'tvshow.clearart': '',
            'tvshow.clearlogo': '',
        },
        'season': episode['season'] if episode['season'] is not None else '',
        'episode': episode['episode'] if episode['episode'] is not None else '',
        'showtitle': episode['title'],
        'plot': '',
        # Up Next leaves out a next episode that was watched (unless set to
        # include them); the next one in order is offered either way
        'playcount': 0,
        'rating': 0,
        'firstaired': '',
        'runtime': episode['duration'] or 0,
    }


def play_url(episode):
    """
    The plugin url Up Next plays the episode with (Player.Open, or queued in
    Kodi's playlist): no list item was clicked whose label (the file name) Kodi
    would keep for the player, so the label and pictures go along in the url and
    main.py puts them on the item it plays.
    """
    params = {'action': 'play', 'path': episode['path'], 'label': episode['fileName']}
    for art in ('thumb', 'fanart'):
        if episode.get(art):
            params[art] = episode[art]
    return 'plugin://{0}/?{1}'.format(ADDON_ID, urlencode(params))


def send_up_next(data):
    """Up Next's add-on signal (as in its wiki's example code)."""
    request = {
        'jsonrpc': '2.0',
        'id': 1,
        'method': 'JSONRPC.NotifyAll',
        'params': {
            'sender': ADDON_ID + '.SIGNAL',
            'message': 'upnext_data',
            'data': [base64.b64encode(json.dumps(data).encode('utf-8')).decode('ascii')],
        },
    }
    xbmc.executeJSONRPC(json.dumps(request))


def is_ours(url):
    """Streams of this add-on's server (as opposed to other add-ons, or LRT streams)."""
    server = server_url()
    return bool(server) and url.startswith(server + '/')


def reporting():
    """True while the service sends the last report of a playback."""
    try:
        started = float(xbmcgui.Window(10000).getProperty(REPORTING))
    except ValueError:
        return False
    # an older one: the service went away before clearing it
    return time.time() - started < REPORT_TIMEOUT + 5


def wait_for_report():
    """
    Before a listing (main.py): lets the last report of a playback that just
    ended reach the server first, for at most REPORT_WAIT seconds.

    Kodi reloads the list itself when it leaves the player, which then shows
    the new resume point (Continue watching: the next episode). No
    Container.Refresh from here for that: it would run while Kodi's own reload
    is still going, and the two loads of the plugin get mixed up, so Kodi
    loses the list (drops to the parent folder or the Videos root).
    """
    monitor = xbmc.Monitor()
    deadline = time.time() + REPORT_WAIT
    while reporting() and time.time() < deadline:
        if monitor.waitForAbort(0.1):
            break


class Player(xbmc.Player):
    def __init__(self):
        super().__init__()
        self.file_id = None
        self.position = 0
        self.duration = 0
        self.last_report = 0
        # (file_id, position, duration, event, at): retried until it goes through
        self.unsent = None
        # Up Next: the episode it offers after the playing file, and the
        # position (s) where its popup opens
        self.next_id = None
        self.popup_at = None
        # (file_id, duration, next_id, time): stopped while the popup was up
        self.left = None

    def onAVStarted(self):
        try:
            url = self.getPlayingFile()
        except RuntimeError:
            url = ''
        match = FILE_ID.search(url) if is_ours(url) else None
        file_id = int(match.group(1)) if match else None

        # in case another file was playing; Up Next's "Watch now" (the offered
        # episode replaces it) makes it watched, wherever it was
        self.finish('end' if self.goes_on_to(file_id) else 'stop')
        self.end_left(file_id)
        if file_id is None:
            return
        self.file_id = file_id
        self.position = 0
        self.duration = 0
        self.update()
        self.send('start')
        self.offer_next()

    def onPlayBackPaused(self):
        if self.file_id is not None:
            self.update()
            self.send('pause')

    def onPlayBackStopped(self):
        self.finish('stop')

    def onPlayBackEnded(self):
        if self.file_id is not None and not self.near_end():
            # a stream that broke off, not the end of the file: keeps the resume point
            log('#{0} ended at {1} of {2} s, counted as stopped there'.format(
                self.file_id, int(self.position), int(self.duration)), xbmc.LOGWARNING)
            self.finish('stop')
        else:
            self.finish('end')

    def onPlayBackError(self):
        self.finish('stop')

    def tick(self):
        """Every second, from the service loop."""
        if self.unsent and time.time() - self.last_report >= REPORT_EVERY:
            self.last_report = time.time()
            if report(*self.unsent):
                self.unsent = None

        if self.file_id is None:
            return
        self.update()
        if time.time() - self.last_report >= REPORT_EVERY and not xbmc.getCondVisibility('Player.Paused'):
            self.send('tick')

    def update(self):
        # after a stop there's no time to ask for, the last one known is reported
        try:
            if self.isPlayingVideo():
                self.position = self.getTime()
                self.duration = self.getTotalTime() or self.duration
        except RuntimeError:
            pass

    def finish(self, event):
        if self.file_id is None:
            return
        if event == 'end':
            self.position = self.duration
        elif event == 'stop' and self.popup_up():
            # maybe "Watch now", see end_left()
            self.left = (self.file_id, self.duration, self.next_id, time.time())
        # the list Kodi reloads now waits for it (wait_for_report)
        home = xbmcgui.Window(10000)
        home.setProperty(REPORTING, str(time.time()))
        try:
            self.send(event)
        finally:
            home.clearProperty(REPORTING)
        self.file_id = None
        self.next_id = None
        self.popup_at = None

    def send(self, event):
        self.deliver((self.file_id, self.position, self.duration, event))

    def deliver(self, args):
        """args: (file_id, position, duration, event)"""
        self.last_report = time.time()
        if report(*args):
            if self.unsent and self.unsent[0] == args[0]:
                self.unsent = None
        else:
            self.unsent = args + (int(time.time() * 1000),)

    def offer_next(self):
        """Tells Up Next the episode after the playing file (none after movies and last episodes)."""
        try:
            up_next = get_json('/api/all/next/' + str(self.file_id))
        except Exception as e:
            log('next episode not known: {0}'.format(e), xbmc.LOGWARNING)
            return
        current = up_next.get('current')
        upcoming = up_next.get('next')
        duration = self.duration or (current or {}).get('duration') or 0
        if not current or not upcoming or not duration:
            return
        # Up Next takes whole seconds before the end
        notification_time = int(round(duration * (1 - up_next.get('popupAt', 0.9))))
        if notification_time < 1:
            return

        self.next_id = upcoming['fileId']
        self.popup_at = duration - notification_time
        send_up_next({
            'current_episode': up_next_episode(current),
            'next_episode': up_next_episode(upcoming),
            'play_url': play_url(upcoming),
            'notification_time': notification_time,
            # intros and recaps marked by the file's chapters: Up Next's Skip button
            'skip_segments': current.get('skip') or [],
        })
        log('Up Next: #{0} after #{1}, from {2} s'.format(self.next_id, self.file_id, int(self.popup_at)))

    def near_end(self):
        """
        True if the last known position (at most a second old) is where a file
        ends; an unknown duration leaves it to the server (its own duration).
        """
        return self.duration > 0 and self.position >= self.duration * END_RATIO

    def popup_up(self):
        """True once the playing file is where Up Next's popup opens."""
        return (self.next_id is not None and self.popup_at is not None
                and self.position >= self.popup_at - UP_NEXT_MARGIN)

    def goes_on_to(self, file_id):
        """True if file_id starting now is Up Next's "Watch now" for the playing file."""
        return self.file_id is not None and file_id is not None and file_id == self.next_id and self.popup_up()

    def end_left(self, file_id):
        """
        "Watch now" that stopped the playing file before the offered episode
        started: now that it started, the stopped one is watched.
        """
        left, self.left = self.left, None
        if left and file_id is not None and file_id == left[2] and time.time() - left[3] < UP_NEXT_SWITCH:
            self.deliver((left[0], left[1], left[1], 'end'))


def run():
    monitor = xbmc.Monitor()
    player = Player()
    while not monitor.waitForAbort(1):
        player.tick()


if __name__ == '__main__':
    run()
