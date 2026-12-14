"""模拟 ADB、端口和浏览器。测试不会启动模拟器或连接游戏。"""

import errno
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, call, patch

from web import __main__ as launcher
from web import pixel


class PixelLauncherTests(TestCase):
    def setUp(self):
        quiet = patch("builtins.print")
        quiet.start()
        self.addCleanup(quiet.stop)

    def test_only_named_android_emulator_is_selected(self):
        devices = ("List of devices attached\n"
                   "123456789 device\nemulator-5554 offline\nemulator-5556 device\n"
                   "emulator-5558 device\nemulator-5560 device")
        with patch.object(pixel, "run", side_effect=[
                devices, pixel.LaunchError("offline"), "Other\nOK", pixel.AVD + "\nOK", "1"]) as run, \
                patch.object(pixel.subprocess, "Popen") as launch:
            self.assertEqual(pixel.ready_pixel("adb"), "emulator-5560")
            self.assertEqual([c.args[2] for c in run.call_args_list[1:]],
                             ["emulator-5556", "emulator-5558", "emulator-5560", "emulator-5560"])
            launch.assert_not_called()

    def test_cold_boot_waits_for_target_to_finish_starting(self):
        with patch.object(pixel, "tool", return_value="emulator"), \
                patch.object(pixel, "find_pixel", side_effect=[None, None, "emulator-5556"]), \
                patch.object(pixel, "run", side_effect=[pixel.AVD, "0", "1"]), \
                patch.object(pixel.time, "sleep"), patch.object(pixel.subprocess, "Popen") as launch:
            launch.return_value.poll.return_value = None
            self.assertEqual(pixel.ready_pixel("adb"), "emulator-5556")
            self.assertEqual(launch.call_args.args[0], ["emulator", "-avd", pixel.AVD])
            launch.assert_called_once()

    def test_missing_avd_or_chrome_has_clear_error(self):
        with patch.object(pixel, "tool", return_value="emulator"), patch.object(pixel, "run", return_value=""):
            with self.assertRaisesRegex(pixel.LaunchError, pixel.AVD):
                pixel.ready_pixel("adb")
            with self.assertRaisesRegex(pixel.LaunchError, "Chrome"):
                pixel.connect("adb", "emulator-5554", 10784)

    def test_forward_only_panel_on_selected_emulator(self):
        for port in [10784, 10785]:
            with self.subTest(port=port), patch.object(pixel, "run", side_effect=["package:Chrome.apk", "", "", "", "Status: ok"]) as run:
                pixel.connect("adb", "emulator-5556", port)
                target = ("adb", "-s", "emulator-5556")
                for invocation in run.call_args_list:
                    self.assertEqual(invocation.args[:3], target)
                self.assertIn(call(*target, "reverse", "--no-rebind", "tcp:10784", f"tcp:{port}"),
                              run.call_args_list)
                self.assertIn("http://127.0.0.1:10784/", run.call_args.args)
                self.assertIn("com.android.chrome", run.call_args.args)

    def test_reuse_matching_forward_and_never_replace_another_target(self):
        with patch.object(pixel, "run", side_effect=["package:Chrome", "host-1 tcp:10784 tcp:10784", "", "Status: ok"]) as run:
            pixel.connect("adb", "emulator-5554", 10784)
            self.assertEqual(run.call_count, 4)
        with patch.object(pixel, "run", side_effect=["package:Chrome", "host-1 tcp:10784 tcp:8888"]) as run:
            with self.assertRaisesRegex(pixel.LaunchError, "tcp:8888"):
                pixel.connect("adb", "emulator-5554", 10784)
            self.assertEqual(run.call_count, 2)

    def test_chrome_error_does_not_leave_a_new_forward_or_remove_a_replacement(self):
        for current in ("10785", "8888"):
            answers = ["package:Chrome", "", "", "", "Status: timeout",
                       f"host-1 tcp:10784 tcp:{current}", ""]
            with self.subTest(current=current), patch.object(pixel, "run", side_effect=answers) as run:
                with self.assertRaises(pixel.LaunchError):
                    pixel.connect("adb", "emulator-5554", 10785)
                removed = call("adb", "-s", "emulator-5554", "reverse", "--remove", "tcp:10784")
                self.assertEqual(removed in run.call_args_list, current == "10785")

    def test_adb_error_on_stderr_does_not_report_success(self):
        result = Mock(returncode=0, stdout="Starting: Intent", stderr="Error: Activity not started")
        with patch.object(pixel.subprocess, "run", return_value=result):
            with self.assertRaisesRegex(pixel.LaunchError, "Activity not started"):
                pixel.run("adb", "shell", "am", "start")

    def test_concurrent_open_cannot_start_two_emulators(self):
        with TemporaryDirectory() as temp, patch.object(pixel, "RUNS", Path(temp)), \
                patch.object(pixel, "tool", return_value="adb"), \
                patch.object(pixel, "ready_pixel", return_value="emulator-5554") as ready, \
                patch.object(pixel, "connect", side_effect=lambda *_: pixel.open_pixel()):
            pixel.open_pixel()
            ready.assert_called_once()

    def test_repeated_launch_does_not_start_a_second_service(self):
        with patch.object(launcher.socket, "socket") as sock, patch.object(launcher, "create_app") as app, \
                patch.object(launcher, "open_panel", return_value=True) as open_panel, \
                patch("sys.argv", ["web", "--pixel"]):
            sock.return_value.__enter__.return_value.bind.side_effect = OSError(errno.EADDRINUSE, "in use")
            self.assertEqual(launcher.main(), 0)
            app.assert_not_called()
            open_panel.assert_called_once_with(True)

    def test_default_desktop_and_pixel_do_not_open_each_other(self):
        with patch.object(launcher, "HTTPConnection") as http, patch.object(launcher, "open_pixel") as device, \
                patch.object(launcher.webbrowser, "open") as desktop:
            response = Mock(status=200)
            http.return_value.getresponse.return_value = response
            response.read.return_value = "<title>农场小助手</title>".encode()
            self.assertTrue(launcher.open_panel())
            desktop.assert_called_once_with("http://127.0.0.1:10784/")
            device.assert_not_called()
            self.assertTrue(launcher.open_panel(True))
            response.read.return_value = "<title>农场小助手 · 模拟农场</title>".encode()
            self.assertFalse(launcher.open_panel(True))
            desktop.assert_called_once()
            device.assert_called_once()
