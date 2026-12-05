"""Artist / Album / Track browsing with shared Plex accounts."""

import gc
import time

import audioPlayer
import board as tm
import plex
import utils

CONFIG_CHOICES = ["Plex"]
COVER_PATH = "/config/plexalbums_cover.jpg"
PLAYBACK_ICON_SIZE = 16
STATUS_INTERVAL_MS = 10_000
HOUSEKEEPING_INTERVAL_MS = 100
CONTROL_IDLE_MS = 5_000
IDLE_CONTROL_INTERVAL_MS = 50
DEBUG_PUMP_TIMING = False


def print_player_status(player):
    print("Plex playback:", player)
    timing = player.pump_timing
    if isinstance(timing, dict):
        print(
            "Plex pump stages: read=%d ms, decode=%d ms, play=%d ms, copy=%d ms, shift=%d ms, write=%d ms, other=%d ms"
            % tuple(timing[key] for key in ("read", "decode", "play", "copy", "shift", "write", "other"))
        )
        for key in timing:
            timing[key] = 0


def print_pump_timing(max_gap_ms, max_pump_ms):
    print("Plex pump timing: max gap=%d ms, max pump=%d ms" % (max_gap_ms, max_pump_ms))


def print_track_url(player):
    track = player.current_track
    if track is not None and 0 <= track < len(player.playlist):
        print("Decoder URL:", player.playlist[track])


def display_playback_icon(browser, player):
    status = "Stopped" if player.is_stopped() else "Playing" if player.is_playing() else "Paused"
    previous = getattr(browser, "_playback_icon", None)
    if status == previous or (status == "Stopped" and previous is None):
        return
    x = tm.SCREEN_WIDTH - PLAYBACK_ICON_SIZE
    y = min(tm.SCREEN_HEIGHT, tm.SCREEN_VPARTS[0]) - PLAYBACK_ICON_SIZE
    tm.clear_area(x, y, PLAYBACK_ICON_SIZE, PLAYBACK_ICON_SIZE)
    if status == "Playing":
        tm.tft.fill_polygon(tm.PlayPoly, x, y, tm.play_color)
    elif status == "Paused":
        tm.tft.fill_polygon(tm.PausePoly, x, y, tm.pause_color)
    browser._playback_icon = status


def prepare_cover(album):
    if not callable(getattr(tm.tft, "jpg", None)):
        return None
    thumb = getattr(album["album"], "_raw", {}).get("thumb")
    if not thumb:
        return None
    size = min(tm.SCREEN_WIDTH, tm.SCREEN_HEIGHT)
    try:
        if album["client"].plex.download_cover(thumb, size, COVER_PATH):
            return (COVER_PATH, size)
    except Exception:
        print("Plex cover download unavailable")
    return None


def display_cover_title(playback):
    font = getattr(tm, "pfont_tiny", tm.pfont_small)
    ycursor = tm.SCREEN_VPARTS[0] if len(tm.SCREEN_VPARTS) > 1 else tm.SCREEN_HEIGHT - font.HEIGHT
    tracks = playback.get("tracks", [])
    title = tracks[0]["title"] if tracks else ""
    tm.clear_area(0, ycursor, tm.SCREEN_WIDTH, font.HEIGHT)
    tm.write(title, 0, ycursor, font, tm.WHITE, show_end=1, bounds_check=False)


def display_cover(browser, playback):
    cover = playback.get("cover")
    if cover is None:
        return False
    path, size = cover
    browser._display_frame = (None, {})
    try:
        tm.clear_screen()
        browser._playback_icon = None
        tm.tft.jpg(path, (tm.SCREEN_WIDTH - size) // 2, (tm.SCREEN_HEIGHT - size) // 2)
        display_cover_title(playback)
        browser.page = "Cover"
        return True
    except Exception:
        print("Plex cover display unavailable")
        playback["cover"] = None
        browser.page = "Playing"
        display_page(browser, playback["album"], playback["tracks"])
        return False


def configure(choice):
    assert choice in CONFIG_CHOICES
    return plex.configure("plexalbums")


def load_catalog():
    catalog = {}
    for client in plex.get_plex_clients("plexalbums"):
        try:
            albums = client.get_catalog_albums()
        except Exception as error:
            print("Unable to load Plex library %s: %s" % (client.section_name, error))
            continue
        for album in albums:
            album["client"] = client
            catalog.setdefault(album["artist"], []).append(album)
    for albums in catalog.values():
        albums.sort(key=lambda row: (row["release_date"] or "9999", row["title"].lower()))
    return catalog


def artist_sort_key(name):
    normalized = str(name).lower()
    return normalized[4:] if normalized.startswith("the ") else normalized


class Browser:
    def __init__(self, catalog, recent_artists=()):
        self.catalog = catalog
        self.artists = sorted(catalog, key=artist_sort_key)
        self.artist_index = 0
        self.album_index = 0
        self.track_index = 0
        self.tracks = None
        self.page = "Artist"
        self.set_recent_artists(recent_artists)

    def set_recent_artists(self, recent_artists):
        artist = self.artist
        self.recent_artists = []
        for name in recent_artists:
            if name not in self.recent_artists:
                self.recent_artists.append(name)
            if len(self.recent_artists) == 15:
                break
        self.artists = [name for name in self.recent_artists if name in self.catalog] + sorted(
            self.catalog, key=artist_sort_key
        )
        self.artist_index = self.artists.index(artist) if artist in self.artists else 0

    def record_played_artist(self, state):
        self.set_recent_artists([self.artist] + self.recent_artists)
        state["recent_artists"] = list(self.recent_artists)

    @property
    def artist(self):
        return self.artists[self.artist_index] if self.artists else ""

    @property
    def albums(self):
        return self.catalog.get(self.artist, [])

    @property
    def album(self):
        return self.albums[self.album_index] if self.albums else None

    def get_tracks(self):
        if self.tracks is None:
            album = self.album
            self.tracks = [] if album is None else album["client"].get_album_tracks(album["album"])
            self.tracks.sort(key=lambda row: (row.get("disc_number", 1), row["track_number"]))
        return self.tracks

    def turn(self, page, delta):
        previous_page = self.page
        self.page = page
        if page == "Artist" and self.artists and delta:
            self.artist_index = (self.artist_index + delta) % len(self.artists)
            self.album_index = self.track_index = 0
            self.tracks = None
        elif page == "Album" and (previous_page == "Artist" or (self.albums and delta)):
            if previous_page == "Artist":
                self.album_index = 0
            else:
                self.album_index = (self.album_index + delta) % len(self.albums)
            self.track_index = 0
            self.tracks = None
        elif page == "Track":
            tracks = self.get_tracks()
            if previous_page in ("Artist", "Album"):
                self.track_index = 0
            else:
                self.track_index = (self.track_index + delta) % len(tracks) if tracks else 0

    def restore_playback(self, playback):
        selection = playback.get("selection")
        if selection is not None:
            self.artist_index, self.album_index, self.tracks = selection
            remaining = playback.get("tracks", [])
            self.track_index = self.tracks.index(remaining[0]) if remaining else 0
        self.page = "Playing"

    def play_selection(self, player):
        tracks = self.get_tracks()
        if not tracks:
            return False
        start = self.track_index if self.page == "Track" else 0
        player.stop()
        player.set_playlist(
            [row["title"] for row in tracks[start:]],
            [row["stream_url"] for row in tracks[start:]],
        )
        player.play()
        return True


def display_page(browser, playing=None, track_names=()):
    font = getattr(tm, "pfont_tiny", tm.pfont_small)
    height = font.HEIGHT
    bottom = min(tm.SCREEN_HEIGHT, tm.SCREEN_VPARTS[0]) if len(tm.SCREEN_VPARTS) > 1 else tm.SCREEN_HEIGHT
    bottom -= PLAYBACK_ICON_SIZE
    page = browser.page
    entries = []

    def write(text, x, y, font, color, show_end):
        available_lines = max(0, (bottom - y) // font.HEIGHT)
        if available_lines:
            text = "\n".join(text.split("\n")[:available_lines])
            entries.append((text, x, y, font, color, show_end))

    write(page, 0, 0, font, tm.YELLOW, show_end=1)
    ycursor = height
    if page != "Artist":
        artist = playing[0] if page == "Playing" and playing else browser.artist
        write(artist, 0, ycursor, font, tm.GREEN, show_end=1)
        ycursor += height
    if page in ("Track", "Playing") and browser.album:
        title = playing[1] if page == "Playing" and playing else browser.album["title"]
        title = tm.add_line_breaks(title, 0, font, -3)
        write(title, 0, ycursor, font, tm.YELLOW, show_end=0)
        ycursor += height * len(title.split("\n"))
    if page == "Artist":
        labels, index = browser.artists, browser.artist_index
    elif page == "Album":
        labels = [row["title"] for row in browser.albums]
        index = browser.album_index
    elif page == "Track":
        track_rows = browser.get_tracks()
        labels = ["%s %s" % (row["track_number"], row["title"]) for row in track_rows]
        index = browser.track_index
    else:
        track_rows = [
            row if isinstance(row, dict) else {"track_number": position + 1, "title": row}
            for position, row in enumerate(track_names)
            if row
        ]
        labels, index = ["%s %s" % (row["track_number"], row["title"]) for row in track_rows], 0
    nlines = max(1, (bottom - ycursor) // height)
    start = nlines * (index // nlines)
    end = min(start + nlines, len(labels))
    if page == "Album":
        labels = [
            tm.add_line_breaks((">" if position == index else "") + label, 0, font, -3) for position, label in enumerate(labels)
        ]
        start = 0
        used_lines = 0
        for position, label in enumerate(labels):
            lines = len(label.split("\n"))
            if used_lines + lines > nlines and position > start:
                if position > index:
                    break
                start = position
                used_lines = 0
            used_lines += lines
        else:
            position = len(labels)
        end = position
    selected_text = None
    selected_lines = 1
    if page in ("Track", "Playing") and labels:
        selected_text = ">" + track_rows[index]["title"]
        if nlines > 1:
            selected_text = tm.add_line_breaks(selected_text, 0, font, -2)
            selected_lines = len(selected_text.split("\n"))
            if selected_lines > 1 and index == start + nlines - 1:
                start += 1
                end = min(start + nlines, len(labels))
    if not labels:
        write("No playable tracks" if page == "Track" else "No items", 0, ycursor, font, tm.WHITE, show_end=1)
    for position in range(start, end):
        selected = position == index
        if page in ("Track", "Playing") and selected_lines > 1 and position == index + 1:
            ycursor += height
            continue
        prefix = ">" if selected and page != "Album" else ""
        write(
            selected_text if page in ("Track", "Playing") and selected else prefix + labels[position],
            0,
            ycursor,
            font,
            tm.WHITE if selected else tm.PURPLE,
            show_end=0 if page == "Album" or (page in ("Track", "Playing") and selected_lines > 1 and selected) else 1,
        )
        ycursor += height * (len(labels[position].split("\n")) if page == "Album" else 1)
    rows = {}
    for text, x, y, entry_font, color, show_end in entries:
        for offset, line in enumerate(text.split("\n")):
            row_y = y + offset * height
            if row_y + height <= bottom:
                rows[row_y] = (line, x, entry_font, color, show_end)
    display_key = (tm, font, height, bottom, page)
    previous_key, previous_rows = getattr(browser, "_display_frame", (None, {}))
    full_redraw = previous_key != display_key
    if full_redraw:
        tm.clear_screen()
        browser._playback_icon = None
        changed = set(rows)
    else:
        changed = {row_y for row_y in set(rows) | set(previous_rows) if rows.get(row_y) != previous_rows.get(row_y)}
        for row_y in sorted(changed):
            tm.clear_area(0, row_y, tm.SCREEN_WIDTH, height)
    for text, x, y, entry_font, color, show_end in entries:
        if any(y + offset * height in changed for offset in range(len(text.split("\n")))):
            tm.write(text, x, y, entry_font, color, show_end=show_end)
    if full_redraw:
        tm.label_soft_knobs("Artist", "Album", "Track", (tm.BLACK, tm.GREEN, tm.RED))
    browser._display_frame = (display_key, rows)


def main_loop(browser, player, state, playback):
    knobs = (tm.m, tm.d, tm.y)
    pages = ("Artist", "Album", "Track")
    for knob in knobs:
        knob._range_mode = knob.RANGE_UNBOUNDED
        knob._value = 0
    previous = [knob.value() for knob in knobs]
    buttons = (tm.pSelect, tm.pPlayPause, tm.pStop, tm.pRewind, tm.pFFwd, tm.pPower, tm.pMSw, tm.pDSw, tm.pYSw)
    button_values = [button.value() for button in buttons]
    power_pressed = None
    resume_at = None
    last_browse_time = None
    last_activity_time = time.ticks_ms()
    last_control_time = last_activity_time
    last_control_scan = last_activity_time
    last_work_time = last_activity_time
    work_delay = 0
    last_status_time = None
    last_logged_playlist = None
    last_logged_track = None
    last_pump_end = None
    max_gap_ms = 0
    max_pump_ms = 0
    pump_timing_enabled = DEBUG_PUMP_TIMING
    was_playing = player.is_playing()
    display_page(browser)
    display_playback_icon(browser, player)
    while True:
        if pump_timing_enabled:
            pump_started = time.ticks_ms()
        player.audio_pump()
        now = time.ticks_ms()
        if pump_timing_enabled:
            pump_ms = time.ticks_diff(now, pump_started)
            if pump_ms > max_pump_ms:
                max_pump_ms = pump_ms
            if last_pump_end is not None:
                gap_ms = time.ticks_diff(pump_started, last_pump_end)
                if gap_ms > max_gap_ms:
                    max_gap_ms = gap_ms
            last_pump_end = now
        playing = player.is_playing()
        if playing:
            last_activity_time = now
        # Audio playback keeps the screen awake, but does not count as control activity.
        if (
            playing
            and time.ticks_diff(now, last_control_time) >= CONTROL_IDLE_MS
            and time.ticks_diff(now, last_control_scan) < IDLE_CONTROL_INTERVAL_MS
            and buttons[1].value() == button_values[1]
            and buttons[2].value() == button_values[2]
            and playing == was_playing
            and time.ticks_diff(now, last_work_time) < work_delay
        ):
            continue
        last_control_scan = now
        controls_changed = False
        position = 0
        while position < len(knobs):
            if knobs[position].value() != previous[position]:
                controls_changed = True
                break
            position += 1
        if not controls_changed:
            position = 0
            while position < len(buttons):
                if buttons[position].value() != button_values[position]:
                    controls_changed = True
                    break
                position += 1
        if controls_changed:
            last_control_time = now
        if not controls_changed and playing == was_playing and time.ticks_diff(now, last_work_time) < work_delay:
            continue
        last_work_time = now
        was_playing = playing
        for position, knob in enumerate(knobs):
            value = knob.value()
            if value != previous[position]:
                last_browse_time = time.ticks_ms()
                last_activity_time = last_browse_time
                tm.power(1)
                browser.turn(pages[position], value - previous[position])
                previous[position] = value
                display_page(browser)
        for position, button in enumerate(buttons):
            value = button.value()
            if value == button_values[position]:
                continue
            button_values[position] = value
            last_activity_time = time.ticks_ms()
            if value:
                if button == tm.pPower:
                    power_pressed = None
                continue
            if button == tm.pPower:
                power_pressed = time.ticks_ms()
                resume_at = None
                if tm.power():
                    player.pause()
                    tm.power(0)
                else:
                    tm.power(1)
                    if browser.page != "Cover" or not display_cover(browser, playback):
                        display_page(browser, playback["album"], playback["tracks"])
                continue
            if button == tm.pMSw:
                tm.screen_off()
                continue
            if not tm.power():
                continue
            if button not in (tm.pRewind, tm.pFFwd):
                tm.screen_on()
            if button == tm.pSelect or (button == tm.pPlayPause and not player.playlist):
                last_browse_time = time.ticks_ms()
                if browser.page == "Artist":
                    browser.turn("Album", 0)
                    display_page(browser)
                elif browser.get_tracks():
                    playback["album"] = (browser.artist, browser.album["title"])
                    start = browser.track_index if browser.page == "Track" else 0
                    playback["playlist"] = browser.get_tracks()[start:]
                    player.stop()
                    playback["cover"] = prepare_cover(browser.album)
                    if browser.play_selection(player):
                        browser.record_played_artist(state)
                        playback["cover_time"] = time.ticks_ms()
                        playback["selection"] = (browser.artist_index, browser.album_index, browser.get_tracks())
                        resume_at = None
                        state["artist"] = browser.artist
                        state["album_key"] = str(browser.album["rating_key"])
                        client = browser.album["client"]
                        state["album_source"] = [client.plex_user, client.server_name, client.section_name]
                        state["volume"] = player.get_volume()
                        utils.save_state(state, "plexalbums")
                        browser.page = "Playing"
                    display_page(browser, playback["album"], playback["tracks"])
                else:
                    browser.page = "Track"
                    display_page(browser)
            elif button == tm.pPlayPause:
                if player.is_playing():
                    player.pause()
                    resume_at = None
                else:
                    player.play()
                    if browser.page != "Cover":
                        browser.page = "Playing"
                    playback["cover_time"] = time.ticks_ms()
                if browser.page != "Cover":
                    display_page(browser, playback["album"], playback["tracks"])
            elif button == tm.pStop:
                resume_at = None
                player.stop()
            elif button in (tm.pRewind, tm.pFFwd):
                if not tm.screen_state():
                    volume = player.get_volume() + (-1 if button == tm.pRewind else 1)
                    player.set_volume(max(1, min(11, volume)))
                    state["volume"] = player.get_volume()
                    utils.save_state(state, "plexalbums")
                else:
                    resume = player.is_playing() or resume_at is not None
                    player.rewind() if button == tm.pRewind else player.ffwd()
                    if resume:
                        resume_at = time.ticks_add(time.ticks_ms(), 1000)
            elif button == tm.pDSw or button == tm.pYSw:
                last_browse_time = time.ticks_ms()
                browser.turn("Album" if button == tm.pDSw else "Track", 0)
                display_page(browser)
        if (
            last_browse_time is not None
            and browser.page not in ("Playing", "Cover")
            and player.is_playing()
            and playback["album"] is not None
            and tm.power()
            and time.ticks_diff(time.ticks_ms(), last_browse_time) >= 30_000
        ):
            browser.restore_playback(playback)
            playback["cover_time"] = time.ticks_ms()
            last_browse_time = None
            if playback.get("cover") is not None:
                display_cover(browser, playback)
            else:
                display_page(browser, playback["album"], playback["tracks"])
        if (
            browser.page == "Playing"
            and playback.get("cover") is not None
            and player.is_playing()
            and tm.power()
            and tm.screen_state()
            and time.ticks_diff(time.ticks_ms(), playback["cover_time"]) >= 30_000
        ):
            display_cover(browser, playback)
        if resume_at is not None and time.ticks_diff(time.ticks_ms(), resume_at) >= 0:
            resume_at = None
            if player.playlist and tm.power():
                player.play()
        display_playback_icon(browser, player)
        if (
            not player.is_playing()
            and tm.screen_state()
            and time.ticks_diff(time.ticks_ms(), last_activity_time) >= 30 * 60_000
        ):
            tm.screen_off()
        if power_pressed is not None and time.ticks_diff(time.ticks_ms(), power_pressed) > 1250:
            tm.power(1)
            return
        if player.is_stopped():
            last_logged_playlist = None
            last_logged_track = None
        else:
            if player.playlist is not last_logged_playlist or player.current_track != last_logged_track:
                print_track_url(player)
                last_logged_playlist = player.playlist
                last_logged_track = player.current_track
            if last_status_time is None or time.ticks_diff(now, last_status_time) >= STATUS_INTERVAL_MS:
                print_player_status(player)
                if pump_timing_enabled:
                    print_pump_timing(max_gap_ms, max_pump_ms)
                    max_gap_ms = max_pump_ms = 0
                last_status_time = now
        work_delay = HOUSEKEEPING_INTERVAL_MS
        for started, interval in (
            (last_status_time, STATUS_INTERVAL_MS),
            (last_browse_time, 30_000),
            (playback.get("cover_time"), 30_000),
            (last_activity_time, 30 * 60_000),
            (power_pressed, 1251),
        ):
            if started is not None:
                remaining = interval - time.ticks_diff(now, started)
                if remaining > 0:
                    work_delay = min(work_delay, remaining)
        if resume_at is not None:
            remaining = time.ticks_diff(resume_at, now)
            if remaining > 0:
                work_delay = min(work_delay, remaining)


def run():
    tm.power(1)
    tm.clear_screen()
    tm.write("Loading Plex albums", 0, 0, tm.pfont_small, tm.YELLOW, show_end=1)
    catalog = load_catalog()
    if not catalog:
        tm.clear_screen()
        message = (
            "No Plex libraries selected" if plex.get_configured_section_count("plexalbums") == 0 else "No Plex albums found"
        )
        tm.write(message, 0, 0, tm.pfont_small, tm.YELLOW, show_end=1)
        return -1
    state = utils.load_state("plexalbums")
    browser = Browser(catalog, state.get("recent_artists", []))
    if state.get("artist") in browser.artists:
        browser.artist_index = browser.artists.index(state["artist"])
        for position, album in enumerate(browser.albums):
            client = album["client"]
            source = [client.plex_user, client.server_name, client.section_name]
            if str(album["rating_key"]) == state.get("album_key") and source == state.get("album_source", source):
                browser.album_index = position
                break
    playback = {"album": None, "tracks": (), "playlist": []}

    def display_tracks(*track_names):
        remaining = len([name for name in track_names if name])
        playlist = playback["playlist"]
        playback["tracks"] = playlist[len(playlist) - remaining :] if remaining else []
        if browser.page == "Playing":
            display_page(browser, playback["album"], playback["tracks"])
        elif browser.page == "Cover":
            display_cover_title(playback)

    player = audioPlayer.AudioPlayer(callbacks={"display": display_tracks}, debug=False)
    player.read_chunk_size = None
    if DEBUG_PUMP_TIMING:
        player.pump_timing = {key: 0 for key in ("read", "decode", "play", "copy", "shift", "write", "other")}
    player.set_volume(state.get("volume", 11))
    try:
        main_loop(browser, player, state, playback)
    finally:
        player.reset_player()
        gc.collect()
    return -1
