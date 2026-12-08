from __future__ import absolute_import, print_function, unicode_literals
import Live
from _Framework.ControlSurface import ControlSurface
from _Framework.ButtonElement import ButtonElement
from _Framework.SessionComponent import SessionComponent
from _Framework.ButtonMatrixElement import ButtonMatrixElement
from _Framework.InputControlElement import MIDI_NOTE_TYPE

CHANNEL = 0                                   # MIDI channel 1
TRACK_STOP = (65, 66, 67, 68, 69, 70, 71, 72)
NUM_TRACKS = 8
NUM_SCENES = 8

# ---------------------------------------------------------------------------
# LED feedback (Live -> TouchOSC)
#
# For every pad (pad = scene * NUM_TRACKS + track = 0..63) two Control Change
# messages are sent:
#   channel 16, CC <pad>, value = STATE_*       (what the pad is doing)
#   channel 15, CC <pad>, value = clip colour   (Live colour_index 0..69)
# The TouchOSC layout (script on `ledRx`) turns them into pad colours.
# ---------------------------------------------------------------------------
STATE_CHANNEL = 15                            # MIDI channel 16 (0-based)
COLOR_CHANNEL = 14                            # MIDI channel 15 (0-based)
CC_STATUS = 0xB0

STATE_EMPTY = 0     # no clip            -> LED off / grey
STATE_STOPPED = 1   # clip, not playing  -> clip colour (from the .als)
STATE_PLAYING = 2   # clip is playing    -> solid green
STATE_QUEUED = 3    # clip is triggered / next to play -> blinking green

RESYNC_TICKS = 20   # re-send everything every ~2 s (update_display = 100 ms)


class SilentButton(ButtonElement):
    """Button that only receives. Stops the Framework echoing its own
    feedback (note 0-72) back to TouchOSC, which would fight our LED CCs."""

    def send_midi(self, *args, **kwargs):
        pass


class Custom_Script(ControlSurface):
    def __init__(self, c_instance):
        super(Custom_Script, self).__init__(c_instance)
        self._last_sent = {}
        self._listeners = []            # (object, property, callback)
        self._clip_listeners = {}       # (track, scene) -> [(clip, prop, cb)]
        self._tick = 0

        with self.component_guard():
            # Clip grid
            matrix = ButtonMatrixElement()
            for row in range(NUM_SCENES):
                matrix.add_row([
                    SilentButton(True, MIDI_NOTE_TYPE, CHANNEL,
                                 row * NUM_TRACKS + col)
                    for col in range(NUM_TRACKS)
                ])
            session = SessionComponent(NUM_TRACKS, NUM_SCENES)
            session.set_clip_launch_buttons(matrix)

            # Track stop
            stop_buttons = tuple(
                SilentButton(True, MIDI_NOTE_TYPE, CHANNEL, note)
                for note in TRACK_STOP
            )
            session.set_stop_track_clip_buttons(stop_buttons)

            # LED feedback
            self._add_listener(self.song(), 'visible_tracks',
                               self._on_structure_changed)
            self._add_listener(self.song(), 'scenes',
                               self._on_structure_changed)
            self._rebuild_listeners()

        self._send_all(force=True)
        self._log_follow_action_support()
        self.show_message('Custom_Script loaded')
        self.log_message('Custom_Script: setup complete')

    # ------------------------------------------------------------------
    # Listener bookkeeping
    # ------------------------------------------------------------------
    def _add_listener(self, obj, prop, callback):
        try:
            getattr(obj, 'add_%s_listener' % prop)(callback)
            self._listeners.append((obj, prop, callback))
            return True
        except Exception as e:
            self.log_message('Custom_Script: cannot listen to %s: %s' % (prop, e))
            return False

    def _remove_listener(self, obj, prop, callback):
        try:
            has = getattr(obj, '%s_has_listener' % prop)
            if has(callback):
                getattr(obj, 'remove_%s_listener' % prop)(callback)
        except Exception:
            pass  # object already gone (e.g. deleted clip)

    def _remove_clip_listeners(self, key):
        for clip, prop, cb in self._clip_listeners.pop(key, []):
            self._remove_listener(clip, prop, cb)

    def _group_main_track(self, group_track):
        """Return the first child track inside a Group track (works folded or unfolded)."""
        all_tracks = list(self.song().tracks)
        for tr in all_tracks:
            try:
                if tr.group_track == group_track:
                    return tr
            except Exception:
                pass
        try:
            idx = all_tracks.index(group_track)
            if idx + 1 < len(all_tracks) and all_tracks[idx + 1].is_grouped:
                return all_tracks[idx + 1]
        except Exception:
            pass
        return None

    def _rebuild_listeners(self):
        """(Re)attach listeners to the 8x8 clip slots."""
        for key in list(self._clip_listeners.keys()):
            self._remove_clip_listeners(key)
        for obj, prop, cb in self._listeners:
            if obj is not self.song():
                self._remove_listener(obj, prop, cb)
        self._listeners = [l for l in self._listeners if l[0] is self.song()]

        tracks = list(self.song().visible_tracks)[:NUM_TRACKS]
        for t, track in enumerate(tracks):
            # If this is a Group track, also listen to its first child track's slots
            # so group pads update immediately (even when the group is folded).
            source_track = self._group_main_track(track) if track.is_foldable else track
            slots = list(track.clip_slots)[:NUM_SCENES]
            for s, slot in enumerate(slots):
                self._add_listener(slot, 'is_triggered', self._slot_cb(t, s))
                if not track.is_foldable:
                    self._add_listener(slot, 'has_clip', self._slot_cb(t, s))
                    self._listen_clip(t, s, slot)
                elif source_track is not None and s < len(source_track.clip_slots):
                    src_slot = source_track.clip_slots[s]
                    self._add_listener(src_slot, 'has_clip', self._slot_cb(t, s))
                    self._add_listener(src_slot, 'is_triggered', self._slot_cb(t, s))
                    self._listen_clip(t, s, src_slot)

    def _listen_clip(self, t, s, slot):
        key = (t, s)
        self._remove_clip_listeners(key)
        if not slot.has_clip:
            return
        clip = slot.clip
        entries = []
        for prop in ('playing_status', 'color_index'):
            cb = self._slot_cb(t, s)
            try:
                getattr(clip, 'add_%s_listener' % prop)(cb)
                entries.append((clip, prop, cb))
            except Exception as e:
                self.log_message('Custom_Script: clip %s listener failed: %s'
                                 % (prop, e))
        self._clip_listeners[key] = entries

    def _slot_cb(self, t, s):
        def callback():
            try:
                tracks = self.song().visible_tracks
                track = tracks[t]
                src_track = self._group_main_track(track) if track.is_foldable else track
                if src_track is not None and s < len(src_track.clip_slots):
                    slot = src_track.clip_slots[s]
                    # Clip may have been added/removed: refresh its listeners
                    has_clip = slot.has_clip
                    if has_clip != ((t, s) in self._clip_listeners and
                                    bool(self._clip_listeners[(t, s)])):
                        self._listen_clip(t, s, slot)
            except Exception as e:
                self.log_message('Custom_Script: callback error: %s' % e)
            self._send_slot(t, s)
        return callback

    def _on_structure_changed(self):
        self._rebuild_listeners()
        self._send_all(force=True)

    # ------------------------------------------------------------------
    # Feedback
    # ------------------------------------------------------------------
    def _slot_info(self, t, s):
        """Return (state, colour_index) for the pad at track t / scene s."""
        try:
            tracks = self.song().visible_tracks
            if t >= len(tracks) or s >= len(tracks[t].clip_slots):
                return STATE_EMPTY, 0
            track = tracks[t]
            group_triggered = False
            if track.is_foldable:
                group_triggered = bool(track.clip_slots[s].is_triggered)
                main_track = self._group_main_track(track)
                if main_track is None or s >= len(main_track.clip_slots):
                    return STATE_EMPTY, 0
                slot = main_track.clip_slots[s]
            else:
                slot = track.clip_slots[s]
            if not slot.has_clip:
                return STATE_EMPTY, 0
            clip = slot.clip
            try:
                colour = int(clip.color_index)
            except Exception:
                colour = 0
            if group_triggered or slot.is_triggered:
                state = STATE_QUEUED
            elif clip.is_playing:
                state = STATE_PLAYING
            else:
                state = STATE_STOPPED
            return state, max(0, min(127, colour))
        except Exception as e:
            self.log_message('Custom_Script: _slot_info error: %s' % e)
            return STATE_EMPTY, 0

    def _send_slot(self, t, s, force=False):
        pad = s * NUM_TRACKS + t
        info = self._slot_info(t, s)
        if not force and self._last_sent.get(pad) == info:
            return
        self._last_sent[pad] = info
        state, colour = info
        self._send_midi((CC_STATUS | COLOR_CHANNEL, pad, colour))
        self._send_midi((CC_STATUS | STATE_CHANNEL, pad, state))

    def _send_all(self, force=False):
        for s in range(NUM_SCENES):
            for t in range(NUM_TRACKS):
                self._send_slot(t, s, force)

    def refresh_state(self):
        super(Custom_Script, self).refresh_state()
        self._send_all(force=True)

    def update_display(self):
        super(Custom_Script, self).update_display()
        self._tick += 1
        if self._tick >= RESYNC_TICKS:
            self._tick = 0
            self._send_all(force=True)   # lets TouchOSC (re)connect any time

    def _log_follow_action_support(self):
        """Diagnostics: which follow-action properties does this Live expose?"""
        try:
            for track in self.song().visible_tracks:
                for slot in track.clip_slots:
                    if slot.has_clip:
                        names = [n for n in dir(slot.clip) if 'follow' in n.lower()]
                        self.log_message('Custom_Script: clip follow properties: %s'
                                         % (names or 'none exposed'))
                        return
        except Exception:
            pass

    # ------------------------------------------------------------------
    def disconnect(self):
        self.show_message('Custom_Script disconnected')
        self.log_message('Custom_Script: disconnecting and cleaning up')
        try:
            for key in list(self._clip_listeners.keys()):
                self._remove_clip_listeners(key)
            for obj, prop, cb in self._listeners:
                self._remove_listener(obj, prop, cb)
            self._listeners = []
            # pads back to grey in TouchOSC
            for pad in range(NUM_TRACKS * NUM_SCENES):
                self._send_midi((CC_STATUS | STATE_CHANNEL, pad, STATE_EMPTY))
        except Exception:
            pass
        super(Custom_Script, self).disconnect()


def create_instance(c_instance):
    return Custom_Script(c_instance)
