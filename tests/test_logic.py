"""Tests for the connection logic. Run: python3 -m unittest discover tests
The window tests use a fake cato-sdp: they never touch the real daemon."""
import os
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
TMP = tempfile.mkdtemp(prefix="sdp-shield-test-")
for _v in ("XDG_STATE_HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME"):
    os.environ.pop(_v, None)
os.environ.update(HOME=TMP, FAKE_DIR=TMP, QT_QPA_PLATFORM="offscreen",
                  SDP_SHIELD_CMD=os.path.join(HERE, "fake-cato-sdp"))
sys.path.insert(0, os.path.join(HERE, ".."))
import sdp_shield as g  # noqa: E402

OFFICE = ("Cato Client: 5.8.1.1234\nConnected to CATO VPN via office\n"
          "------------------------------------\nAccount: example-account\nUser: user@example.com\n")
CONNECTED = ('Cato Client: 5.8.1.1234\npop name    = "example-pop"\ntun device  = tun0\n'
             "duration             = 01:02:03\nstate                = STATE_AUTHENTICATED\n"
             "connected_via_office = no\n")


class Parse(unittest.TestCase):
    def test_office_is_its_own_state(self):
        s = g.parse_status(True, OFFICE)
        self.assertTrue(s.office)
        self.assertFalse(s.connected)
        self.assertEqual(s.state, "office")
        self.assertEqual(s.text, "Connected via Office")

    def test_tunnel_with_office_flag_stays_connected(self):
        s = g.parse_status(True, CONNECTED.replace("= no", "= yes")
                           + "Connected to CATO VPN via office\n")
        self.assertEqual(s.state, "connected")

    def test_states(self):
        self.assertEqual(g.parse_status(True, CONNECTED).state, "connected")
        self.assertEqual(g.parse_status(True, "Cato client is disconnected").state, "disconnected")
        self.assertEqual(g.parse_status(True, "state = STATE_CONNECTED_UNAUTH").state, "connecting")
        self.assertEqual(g.parse_status(False, "Failed to connect to Cato client daemon").state,
                         "nodaemon")
        b = g.parse_status(False, "Failed to deserialize cmd")
        self.assertTrue(b.unknown)


class NextStep(unittest.TestCase):
    def test_up(self):
        n = g.next_step
        self.assertEqual(n("up", "disconnected", False, 0, None), "start")
        self.assertEqual(n("up", "disconnected", True, 1, None), "wait")
        self.assertEqual(n("up", "disconnected", False, 1, 2), "wait")       # backoff
        self.assertEqual(n("up", "disconnected", False, 1, 5), "start")
        self.assertEqual(n("up", "disconnected", False, 2, 14), "wait")
        self.assertEqual(n("up", "disconnected", False, 3, 30), "start")
        self.assertEqual(n("up", "disconnected", False, 4, 99), "giveup")
        self.assertEqual(n("up", "disconnected", False, 1, 99, fatal=True), "giveup")
        self.assertEqual(n("up", "connecting", False, 1, 99), "wait")        # never start during login
        self.assertEqual(n("up", "connected", False, 1, 0), "done")
        self.assertEqual(n("up", "office", False, 0, None), "done")
        self.assertEqual(n("up", "nodaemon", False, 0, None), "giveup")

    def test_down(self):
        n = g.next_step
        self.assertEqual(n("down", "connected", False, 0, None), "stop")
        self.assertEqual(n("down", "connecting", False, 0, None), "stop")
        self.assertEqual(n("down", "connected", False, 1, 1), "wait")
        self.assertEqual(n("down", "connected", False, 1, 4), "stop")
        self.assertEqual(n("down", "connected", False, 4, 9), "giveup")
        self.assertEqual(n("down", "disconnected", False, 1, 0), "done")
        self.assertEqual(n("down", "office", False, 0, None), "done")

    def test_idle(self):
        self.assertEqual(g.next_step(None, "connected", False, 0, None), "done")

    def test_safe_args(self):
        self.assertEqual(g.safe_args(["start", "--pin", "123456", "--tcp", "2"]),
                         "start --pin *** --tcp 2")


class Gui(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = g.QApplication.instance() or g.QApplication([])
        cls.saved = (g.RETRY_DELAYS, g.STOP_RETRY)
        g.RETRY_DELAYS = (1, 1, 1)
        g.STOP_RETRY = 1

    @classmethod
    def tearDownClass(cls):
        g.RETRY_DELAYS, g.STOP_RETRY = cls.saved

    def fresh(self, state, scenario=""):
        for f in ("starts", "stops", "calls"):
            p = os.path.join(TMP, f)
            if os.path.exists(p):
                os.remove(p)
        self.put("state", state)
        self.put("scenario", scenario)
        w = g.Window()
        w.settings.s["notifications"] = False
        self.addCleanup(lambda: (w.shutdown(), w.tray.hide(), w.deleteLater()))
        self.spin(lambda: not w.first_poll)
        return w

    def put(self, name, value):
        with open(os.path.join(TMP, name), "w") as f:
            f.write(value)

    def count(self, name):
        try:
            return int(open(os.path.join(TMP, name)).read())
        except OSError:
            return 0

    def spin(self, cond, timeout=15):
        end = time.time() + timeout
        while time.time() < end:
            self.app.processEvents()
            if cond():
                return True
            time.sleep(0.02)
        self.fail("condition not reached in time")

    def test_office_click_sends_nothing(self):
        w = self.fresh("office")
        self.assertEqual(w.status.state, "office")
        self.assertEqual(w.home.status.text(), "Connected via Office")
        self.assertEqual(w.shield.state, "office")
        w.toggle()
        self.spin(lambda: False if time.sleep(0.3) else True)
        self.assertIsNone(w.intent)
        self.assertEqual(self.count("stops") + self.count("starts"), 0)

    def test_connect_retries_until_ok(self):
        w = self.fresh("down", "fail-then-ok")
        w.toggle()                                   # a single click
        self.spin(lambda: w.status.connected and w.intent is None)
        self.assertEqual(self.count("starts"), 3)
        self.assertEqual(w.home.status.text(), "Connected")

    def test_connect_gives_up(self):
        w = self.fresh("down", "always-fail")
        w.toggle()
        self.spin(lambda: self.count("starts") == 4 and w.intent is None)
        self.assertEqual(w.status.state, "disconnected")

    def test_bad_credentials_no_retry(self):
        w = self.fresh("down", "bad-cred")
        w.toggle()
        self.spin(lambda: self.count("starts") == 1 and w.intent is None and not w.busy)
        time.sleep(1.5)
        self.app.processEvents()
        self.assertEqual(self.count("starts"), 1)

    def test_no_second_start_while_auth(self):
        w = self.fresh("down")
        self.put("state", "auth")
        self.spin(lambda: w.status.state == "connecting")
        w.intent, w.attempts = "up", 1               # as after a first start
        w.last_end = g.dt.datetime.now() - g.dt.timedelta(seconds=60)
        for _ in range(3):
            w._reconcile()
        self.assertEqual(self.count("starts"), 0)

    def test_busy_reply_does_not_invert_click(self):
        w = self.fresh("down")
        self.put("state", "busy")                    # the daemon answers "busy"
        w.refresh()
        self.spin(lambda: w.unknown_run >= 1)
        self.assertEqual(w.status.state, "disconnected")
        self.put("state", "down")
        w.toggle()                                   # must connect, not send stop
        self.spin(lambda: w.status.connected and w.intent is None)
        self.assertEqual(self.count("stops"), 0)
        self.assertEqual(self.count("starts"), 1)

    def test_disconnect_retries_when_ignored(self):
        w = self.fresh("up", "stop-ignored-once")
        w.toggle()
        self.spin(lambda: w.status.state == "disconnected" and w.intent is None)
        self.assertEqual(self.count("stops"), 2)

    def test_click_during_connect_reverses(self):
        w = self.fresh("down", "slow")
        w.toggle()                                   # connect (slow start)
        self.spin(lambda: w.busy)
        w.toggle()                                   # change of mind: the click is not lost
        self.assertEqual(w.intent, "down")
        self.spin(lambda: w.intent is None and not w.busy)
        self.assertEqual(w.status.state, "disconnected")
        self.assertEqual(self.count("stops"), 1)

    def test_poll_pace(self):
        w = self.fresh("down")
        self.assertEqual(w.poll.interval(), 15000)   # window hidden
        w.show()
        self.spin(lambda: w.poll.interval() == 3000)
        w.hide()
        self.spin(lambda: w.poll.interval() == 15000)


if __name__ == "__main__":
    unittest.main()
