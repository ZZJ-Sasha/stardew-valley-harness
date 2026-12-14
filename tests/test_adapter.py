import unittest
from unittest.mock import patch

from watering.adapter import AdapterError, RequestTimeout, StarDojoAdapter


class AdapterTests(unittest.TestCase):
    def test_harvest_commands_are_distinct_and_restricted(self):
        self.sock.recv.return_value = b"Message received<EOF>"
        self.adapter.harvest_crop(61, 18, "472")
        self.sock.sendall.assert_called_with(b"harvest_crop%61%18%472")
        self.adapter.harvest_with_scythe(59, 18, "477")
        self.sock.sendall.assert_called_with(b"harvest_with_scythe%59%18%477")
        with self.assertRaises(AdapterError):
            self.adapter.harvest_crop(59, 18, "477")
        with self.assertRaises(AdapterError):
            self.adapter.harvest_with_scythe(60, 18, "472")
        self.assertEqual(self.sock.sendall.call_count, 2)

    def setUp(self):
        patcher = patch("watering.adapter.socket.create_connection")
        self.connect = patcher.start()
        self.addCleanup(patcher.stop)
        self.connection = self.connect.return_value
        self.sock = self.connection.__enter__.return_value
        self.adapter = StarDojoAdapter()

    def test_observe_accepts_fragmented_json_and_terminator(self):
        self.sock.recv.side_effect = [
            b'{"Player":{"Name":"Agent ',
            b'Farming"},"ScreenShot":"AAAA/w=="}<E',
            b"OF>",
        ]
        self.assertEqual(
            self.adapter.observe(),
            {"Player": {"Name": "Agent Farming"}, "ScreenShot": "AAAA/w=="},
        )
        self.assertEqual(self.connect.call_args.args, (("127.0.0.1", 10783),))
        self.sock.sendall.assert_called_once_with(b"observe_v2%3")
        self.connection.__exit__.assert_called_once()

    def test_absolute_move_and_commands_each_use_one_connection(self):
        ack = b"Message received<EOF>"
        self.sock.recv.side_effect = [b"False<EOF>", b"True<EOF>", ack, ack, ack]
        self.assertFalse(self.adapter.move(64, 17))
        self.assertTrue(self.adapter.move(65, 18))
        self.adapter.choose_item(2)
        self.adapter.turn(3)
        self.adapter.use()
        self.assertEqual(
            [call.args[0] for call in self.sock.sendall.call_args_list],
            [b"move%64%17", b"move%65%18", b"choose_item%2", b"turn%3", b"use"],
        )
        self.assertEqual(self.connect.call_count, 5)
        self.assertEqual(self.connection.__exit__.call_count, 5)

    def test_truncated_response_is_not_an_ack(self):
        self.sock.recv.side_effect = [b"Message received", b""]
        with self.assertRaises(AdapterError):
            self.adapter.use()
        self.sock.sendall.assert_called_once_with(b"use")

    def test_dynamic_target_and_boundaries(self):
        self.sock.recv.return_value = b"Message received<EOF>"
        self.adapter.water_crop(59, 18, "477")
        self.sock.sendall.assert_called_once_with(b"water_crop%59%18%477")
        for args in [(59, 18, "472"), (67, 19, "472"), (58, 19, "472"), (64, 18, "472%use")]:
            with self.assertRaises((AdapterError, ValueError)):
                self.adapter.water_crop(*args)
        self.assertEqual(self.sock.sendall.call_count, 1)

    def test_bad_responses_stop(self):
        self.sock.recv.side_effect = [
            b"{<EOF>", b"[]<EOF>", b"Message received<EOF>", b"error<EOF>",
        ]
        for action in (
            self.adapter.observe, self.adapter.observe, lambda: self.adapter.move(1, 1),
            self.adapter.use,
        ):
            with self.assertRaises(AdapterError):
                action()

    def test_mod_blocks_unsafe_actions(self):
        self.sock.recv.return_value = b"blocked<EOF>"
        with self.assertRaisesRegex(AdapterError, "插件拒绝 use"):
            self.adapter.use()
        self.sock.sendall.assert_called_once_with(b"use")

    def test_connection_refused_is_not_retried(self):
        self.connect.side_effect = ConnectionRefusedError()
        with self.assertRaises(AdapterError):
            self.adapter.observe()
        self.connect.assert_called_once()

    def test_timeout_after_send_never_resends_use(self):
        self.sock.recv.side_effect = TimeoutError()
        with self.assertRaises(RequestTimeout):
            self.adapter.use()
        self.sock.sendall.assert_called_once_with(b"use")
        self.connect.assert_called_once()
        self.connection.__exit__.assert_called_once()

    def test_time_budget_is_shared_by_all_reads(self):
        self.sock.recv.return_value = b"partial"
        with patch("watering.adapter.time.monotonic", side_effect=[0, 1, 2, 6]):
            with self.assertRaises(RequestTimeout):
                self.adapter.use()
        self.sock.recv.assert_called_once()
        self.sock.sendall.assert_called_once_with(b"use")

    def test_rejects_oversized_frame(self):
        self.sock.recv.return_value = b"12345678"
        with patch("watering.adapter._MAX_FRAME", 8):
            with self.assertRaises(AdapterError):
                self.adapter.observe()
        self.sock.recv.assert_called_once()

    def test_invalid_arguments_do_not_connect(self):
        for action in (
            lambda: StarDojoAdapter(0),
            lambda: self.adapter.choose_item(-1),
            lambda: self.adapter.choose_item(36),
            lambda: self.adapter.turn(4),
            lambda: self.adapter.turn(False),
            lambda: self.adapter.move("3%use", 2),
        ):
            with self.assertRaises(ValueError):
                action()
        self.connect.assert_not_called()
