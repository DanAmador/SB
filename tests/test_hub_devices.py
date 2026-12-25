"""The page's Devices list (hub_devices.py): adding a computer, what a look at it finds, and giving it projects."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "sb" / "scripts"))
import hub_devices  # noqa: E402
import hub_relay  # noqa: E402

THERE = [sys.executable, "-c", hub_relay.BOOT.split('"')[1]]  # what ssh runs over there, without ssh
CLAUDE = """#!/bin/sh
if [ "$1" = auth ]; then echo '{"loggedIn": %s}'; else echo '2.1.300 (Claude Code)'; fi
"""


class DevicesCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(os.path.realpath(tmp.name))
        self.home = self.root / "hub"
        self.addCleanup(hub_devices._LOOKS.clear)
        self.addCleanup(hub_relay._HELD.clear)
        self.addCleanup(hub_relay._ANSWERS.clear)

    def repo(self, name):
        f = self.root / name
        subprocess.run(["git", "init", "-q", str(f)], check=True)
        return f

    def list(self, items=(), repos=()):
        return hub_devices.listing(self.home, {}, items, repos, again=False)


class RecordTest(DevicesCase):
    def test_a_device_is_named_by_its_address_and_added_once(self):
        add = lambda host: hub_devices.add(self.home, host)
        self.assertEqual([add("me@laptop.local"), add(" ME@laptop.local "), add("you@laptop.local"), add("me@192.168.2.60")],
                         ["laptop", "laptop", "laptop-2", "192.168.2.60"])
        self.assertEqual(add("me@here.local"), "here-2")  # `here` is this computer

    def test_an_address_that_ssh_would_read_as_something_else_is_refused(self):
        for host in ("", "laptop.local", "-oProxyCommand=x@y", "me@-oProxyCommand=x", "me@a b", "me@a;id", "me@a\nid", "me@$(id)"):
            with self.assertRaises(ValueError, msg=repr(host)):
                hub_devices.add(self.home, host)
        self.assertEqual(hub_relay.machines(self.home), {})

    def test_a_project_is_given_away_and_comes_back_with_its_device_gone(self):
        a, b = self.repo("a"), self.repo("b")
        for host in ("me@one.local", "me@two.local"):
            hub_devices.add(self.home, host)
        hub_devices.give(self.home, str(a), "one")
        hub_devices.give(self.home, str(b), "one")
        hub_devices.give(self.home, str(a), "two")
        where = lambda: {p["name"]: p["device"] for p in self.list(repos=[str(a), str(b)])["projects"]}
        self.assertEqual(where(), {"a": "two", "b": "one"})
        self.assertEqual(hub_relay.machine_for(self.home, a)["name"], "two")
        hub_devices.remove(self.home, "two")
        self.assertEqual(where(), {"a": None, "b": "one"})
        hub_devices.give(self.home, str(b), None)
        self.assertIsNone(hub_relay.machine_for(self.home, b))

    def test_a_device_switched_off_keeps_its_projects_which_run_here_meanwhile(self):
        a = self.repo("a")
        hub_devices.add(self.home, "me@one.local")
        hub_devices.give(self.home, str(a), "one")
        change = lambda **d: hub_devices.change(self.home, "switch", d, {})
        looked = mock.Mock()
        now = lambda **kw: mock.Mock(start=kw["target"])  # a look's thread, run at once
        with mock.patch.object(hub_devices, "look", looked), mock.patch.object(hub_devices.threading, "Thread", now):
            change(name="one", on=False)
            self.assertIsNone(hub_relay.machine_for(self.home, a))
            got = hub_devices.listing(self.home, {}, (), (), again=True)
            self.assertEqual(([d["on"] for d in got["devices"]], got["projects"][0]["device"]), ([False], "one"))
            hub_devices.set_device(self.home, "one", accounts=["main"])  # another change leaves the switch
            self.assertIsNone(hub_relay.machine_for(self.home, a))
            hub_devices.change(self.home, "check", {"name": "one"}, {})
            hub_devices.change(self.home, "add", {"host": "me@one.local"}, {})
            looked.assert_not_called()  # it is left alone
            change(name="one", on=True)
            looked.assert_called_once()
        self.assertEqual(hub_relay.machine_for(self.home, a)["name"], "one")
        self.assertNotIn("off", hub_relay.machines(self.home)["one"])
        with self.assertRaisesRegex(ValueError, "true or false"):
            change(name="one", on="no")
        with self.assertRaisesRegex(ValueError, "no device named two"):
            change(name="two", on=False)

    def test_a_project_that_cannot_leave_is_refused_with_its_reason(self):
        a = self.repo("a")
        (a / ".gitmodules").write_text("")
        hub_devices.add(self.home, "me@one.local")
        with self.assertRaisesRegex(ValueError, "submodules"):
            hub_devices.give(self.home, str(a), "one")
        with self.assertRaisesRegex(ValueError, "no device named two"):
            hub_devices.give(self.home, str(self.repo("b")), "two")
        with self.assertRaisesRegex(ValueError, "no project folder"):
            hub_devices.give(self.home, str(self.root / "none"), "one")
        self.assertIn("submodules", self.list(repos=[str(a)])["projects"][0]["why_not"])

    def test_the_list_counts_what_runs_there_and_says_when_it_rests(self):
        hub_devices.add(self.home, "me@one.local")
        log = self.root / "1.log"
        f = hub_relay._job_file(log)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps({"machine": {"name": "one"}}))
        hub_devices._LOOKS["me@one.local"] = {"state": "ready", "words": "Ready.", "fix": None, "where": None, "at": 1.0}
        items = [{"state": "running", "log": str(log)}, {"state": "done", "log": str(log)}, {"state": "running", "log": None}]
        [d] = self.list(items)["devices"]
        self.assertEqual((d["running"], d["state"]), (1, "ready"))
        hub_relay.hold("one", "the connection broke")
        [d] = self.list()["devices"]
        self.assertEqual(d["state"], "resting")
        self.assertIn("the connection broke", d["words"])


class LookTest(DevicesCase):
    """A look over a real connection to a stand-in: this Python, with a home and programs of its own."""

    def setUp(self):
        super().setUp()
        self.there, self.bin = self.root / "there", self.root / "bin"
        self.there.mkdir(), self.bin.mkdir()
        (self.bin / "git").symlink_to("/usr/bin/git")
        self.account(self.there, "uuid-1")
        mine = self.root / "mine"
        mine.mkdir()
        self.account(mine, "uuid-1")
        self.installed = {"other": {"kind": "agy"}, "personal": {"kind": "claude", "dir": str(mine)}}
        hub_devices.set_device(self.home, "one", "me@one.local")
        all_ = hub_relay.machines(self.home)
        all_["one"]["command"] = THERE
        hub_devices.save(self.home, all_)
        env = mock.patch.dict(os.environ, {"PATH": "{}:/bin".format(self.bin), "HOME": str(self.there)})
        env.start()
        self.addCleanup(env.stop)

    def account(self, folder, uuid):
        (folder / ".claude.json").write_text(json.dumps({"oauthAccount": {"accountUuid": uuid, "organizationUuid": "org"}}))

    def claude(self, signed_in):
        (self.bin / "claude").write_text(CLAUDE % signed_in)
        (self.bin / "claude").chmod(0o755)

    def look(self):
        return hub_devices.look(self.home, "one", self.installed)

    def test_a_signed_in_device_is_ready_and_its_account_is_found(self):
        self.claude("true")
        hub_relay.hold("one", "it was off")
        self.assertEqual(self.look()["state"], "ready")
        [d] = self.list()["devices"]
        self.assertEqual((d["state"], d["accounts"], d["claude"]), ("ready", ["personal"], "2.1.300"))
        self.assertNotIn("uuid-1", json.dumps(self.list()))
        self.assertIsNone(hub_relay.held("one"))

    def test_an_account_here_under_two_names_is_the_one_the_hub_can_use(self):
        self.claude("true")
        same = self.installed["personal"]
        for old in ({"hidden": True}, {"login": "expired"}):
            self.installed = {"main": {**same, **old}, "personal": same}
            hub_devices.set_device(self.home, "one", accounts=[])
            self.look()
            self.assertEqual(hub_relay.machines(self.home)["one"]["accounts"], ["personal"], old)
        self.installed = {"main": {**same, "hidden": True}, "personal": same}
        hub_devices.set_device(self.home, "one", accounts=["main"])  # what an earlier look wrote
        self.look()
        self.assertEqual(hub_relay.machines(self.home)["one"]["accounts"], ["personal"])
        self.installed = {"a": same, "b": same}
        hub_devices.set_device(self.home, "one", accounts=["b"])
        self.look()
        self.assertEqual(hub_relay.machines(self.home)["one"]["accounts"], ["b"])

    def test_each_thing_that_is_missing_has_its_one_command(self):
        self.assertIn("Claude Code is missing", self.look()["words"])
        self.claude("false")
        got = self.look()
        self.assertEqual((got["state"], got["fix"], got["where"]), ("setup", "claude update; claude auth login", "there"))
        self.assertEqual(hub_relay.machines(self.home)["one"]["accounts"], [])
        self.claude("true")
        self.account(self.there, "uuid-2")
        self.assertIn("an account this hub does not have", self.look()["words"])

    def test_a_connection_that_fails_says_which_way(self):
        said = lambda err, code=255: hub_devices._found("me@one.local", code, "", err)
        self.assertEqual(said("me@one.local: Permission denied (publickey).")["where"], "key")
        got = said("Host key verification failed.")
        self.assertEqual((got["where"], got["fix"]), ("here", "ssh me@one.local"))
        self.assertEqual(said("ssh: connect to host one.local port 22: Host is down")["state"], "off")
        self.assertIn("Python does not run there", said("'python' is not recognized", 1)["words"])


class KeyTest(unittest.TestCase):
    def test_only_a_plain_public_key_goes_into_a_command(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(Path, "home", return_value=Path(d)):
            self.assertIsNone(hub_devices.key())
            f = Path(d) / ".ssh" / "id_ed25519.pub"
            f.parent.mkdir()
            f.write_text("ssh-ed25519 AAAAC3+/= me@mac\n")
            self.assertEqual(hub_devices.key(), "ssh-ed25519 AAAAC3+/=")
            f.write_text("ssh-ed25519 AAAA'; rm -rf x\n")
            self.assertIsNone(hub_devices.key())


if __name__ == "__main__":
    unittest.main()
