import ast
from pathlib import Path
from types import SimpleNamespace
import unittest


def load_player_methods():
    path = Path(__file__).resolve().parents[1] / "timemachine" / "audioPlayer.py"
    tree = ast.parse(path.read_text())
    player = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "AudioPlayer")
    methods = [node for node in player.body if isinstance(node, ast.FunctionDef) and node.name in ("audio_pump", "read_chunk")]
    for method in methods:
        method.decorator_list = []
    namespace = {"time": SimpleNamespace(ticks_ms=lambda: 0, ticks_diff=lambda end, start: end - start)}
    exec(compile(ast.Module(body=methods, type_ignores=[]), str(path), "exec"), namespace)
    return namespace


METHODS = load_player_methods()


class PumpTests(unittest.TestCase):
    def make_player(self, stopped=False, paused=False, timing=False):
        events = []
        player = SimpleNamespace(
            pump_timing=dict.fromkeys(("read", "decode", "play", "other"), 0) if timing else None,
            InBuffer=SimpleNamespace(buffer_level=lambda: 0.25),
            OutBuffer=SimpleNamespace(buffer_level=lambda: 0.5),
            ReadLoopRunning=True,
            DecodeLoopRunning=True,
            PlayLoopRunning=True,
            is_stopped=lambda: stopped,
            read_chunk=lambda: events.append("read"),
            decode_chunk=lambda: events.append("decode") or 0.5,
            play_chunk=lambda: events.append("paused" if paused else "play"),
        )
        return player, events

    def test_ready_audio_is_serviced_before_network(self):
        for timing in (False, True):
            with self.subTest(timing=timing):
                player, events = self.make_player(timing=timing)
                result = METHODS["audio_pump"](player)
                self.assertEqual(events, ["play", "read", "decode", "play"])
                self.assertEqual(result, 0.25)

    def test_pause_keeps_reading_and_decoding(self):
        player, events = self.make_player(paused=True)
        METHODS["audio_pump"](player)
        self.assertEqual([event for event in events if event != "paused"], ["read", "decode"])

    def test_stopped_player_does_no_work(self):
        player, events = self.make_player(stopped=True)
        self.assertEqual(METHODS["audio_pump"](player), 0.25)
        self.assertEqual(events, [])

    def test_inactive_play_loop_is_not_serviced(self):
        player, events = self.make_player()
        player.PlayLoopRunning = False
        METHODS["audio_pump"](player)
        self.assertEqual(events, ["read", "decode"])


class ReadTests(unittest.TestCase):
    def make_player(self, remaining=100000, available=160 * 1024, data=None):
        requests = []
        written = []
        ended = []
        player = SimpleNamespace(
            sock=SimpleNamespace(readinto=lambda buffer, size: requests.append(size) or data),
            InBuffer=SimpleNamespace(
                Buffer=memoryview(bytearray(160 * 1024)),
                get_write_available=lambda: available,
                get_writePos=lambda: 0,
                bytes_wasWritten=written.append,
            ),
            current_track_length=remaining,
            current_track_bytes_read=0,
            DecodeLoopRunning=False,
            handle_end_of_track_read=lambda: ended.append(True),
        )
        return player, requests, written, ended

    def test_network_read_uses_all_available_input_space(self):
        player, requests, _, _ = self.make_player(remaining=-1)
        METHODS["read_chunk"](player)
        self.assertEqual(requests, [160 * 1024])

    def test_read_respects_remaining_bytes_and_free_space(self):
        for remaining, available, expected in ((100, 10000, 100), (10000, 100, 100), (-1, 100000, 100000)):
            with self.subTest(remaining=remaining, available=available):
                player, requests, _, _ = self.make_player(remaining, available)
                METHODS["read_chunk"](player)
                self.assertEqual(requests, [expected])

    def test_full_input_buffer_does_not_read(self):
        player, requests, _, _ = self.make_player(available=0)
        METHODS["read_chunk"](player)
        self.assertEqual(requests, [])

    def test_received_bytes_are_accounted_for(self):
        player, requests, written, ended = self.make_player(remaining=100, data=100)
        METHODS["read_chunk"](player)
        self.assertEqual(requests, [100])
        self.assertEqual(written, [100])
        self.assertEqual(player.current_track_bytes_read, 100)
        self.assertTrue(player.DecodeLoopRunning)
        self.assertEqual(ended, [True])


if __name__ == "__main__":
    unittest.main()
