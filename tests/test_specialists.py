"""Specialists catalog: package check, install, verify, update, remove. The hub is a fake; state lives in a temp folder."""
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import pathlib
import re
import shutil
import subprocess
import tempfile
import unittest

BIN = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "plugins", "specialists", "bin", "specialists")
loader = importlib.machinery.SourceFileLoader("specialists_cli", BIN)
sp = importlib.util.module_from_spec(importlib.util.spec_from_loader("specialists_cli", loader))
loader.exec_module(sp)

MAN = {"name": "analyst", "kind": "specialist", "version": "0.1.0", "hub": "^1", "icon": "📊", "description": "Analyst",
       "why": "A ready-made analyst", "agent": {"cwd": "~/analyst", "cases": "evals/cases.md", "tools": {
           "need": [], "optional": [{"id": "research", "why": "ads"}, {"id": "web-search", "why": "search"},
                                    {"id": "nope", "why": "not in the hub"}]}}}
CLAUDE = "# analyst\nAgent file: `{AGENT_FILE}`\nFolder `{CWD}`\n"


def package(root, man=None, claude=CLAUDE, extra=None):
    os.makedirs(os.path.join(root, "evals"), exist_ok=True)
    with open(os.path.join(root, "hub-plugin.json"), "w", encoding="utf-8") as f:
        json.dump(MAN if man is None else man, f, ensure_ascii=False)
    with open(os.path.join(root, "evals", "cases.md"), "w", encoding="utf-8") as f:
        f.write("case 1\n")
    if claude is not None:
        with open(os.path.join(root, "CLAUDE.md"), "w", encoding="utf-8") as f:
            f.write(claude)
    for name, text in (extra or {}).items():
        os.makedirs(os.path.dirname(os.path.join(root, name)), exist_ok=True)
        with open(os.path.join(root, name), "w", encoding="utf-8") as f:
            f.write(text)
    return root


def commit(root, message="pkg"):
    git = lambda *a: subprocess.run(["git", "-C", root, *a], check=True, capture_output=True)   # noqa: E731
    if not os.path.isdir(os.path.join(root, ".git")):
        git("init", "-q")
    git("add", "-A")
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", message)


class FakeHub:
    """hub: status --json, version, tools list, session new/reload/close/remove, tools grant, send; records every call.
    obey: an agent asked to take its profile copies it into its agent file, like a real agent would."""
    def __init__(self, state):
        self.state, self.sessions, self.calls = state, {}, []
        self.close_to, self.remove_refused, self.obey = "asleep", False, True

    def agent_file(self, agent):
        return os.path.join(self.state, "agents", "sid-" + agent, "CLAUDE.md")

    def __call__(self, *args):
        self.calls.append(args)
        if args[:2] == ("status", "--json"):
            return 0, json.dumps({"sessions": self.sessions})
        if args[:1] == ("version",):
            return 0, "hub from source: v1.1.3 · abc"
        if args[:2] == ("tools", "list"):
            return 0, "  research    mcp  Ads  risk: external\n  web-search@my-skills plugin Search\n"
        if args[:2] == ("session", "new"):
            self.sessions[args[2]] = {"state": "idle", "session_id": "sid-" + args[2], "kind": "work",
                                      "role": "agent" if "--agent" in args else None}
            return 0, f"accepted: session.requested {args[2]} (#1)"
        if args[:2] == ("session", "close") and args[2] in self.sessions:
            self.sessions[args[2]]["state"] = self.close_to
            return 0, f"accepted: session.close_requested {args[2]} (#2)"
        if args[:2] == ("session", "remove") and args[2] in self.sessions:
            if self.remove_refused:
                return 1, "rejected: the hub or the owner does this, ask the hub"
            self.sessions[args[2]]["state"] = "removed"
            return 0, f"accepted: session.remove_requested {args[2]} (#3)"
        if args[:1] == ("send",) and self.obey and args[1] in self.sessions:
            m = re.search(r"with the content of (.+?), exactly", args[2])
            if m:
                os.makedirs(os.path.dirname(self.agent_file(args[1])), exist_ok=True)
                shutil.copyfile(m.group(1), self.agent_file(args[1]))
        return 0, "ok"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, "state")
        self.saved = {k: os.environ.get(k) for k in ("HUB_STATE_DIR", "HUB_CONFIG", "HUB_SESSION")}
        os.environ["HUB_STATE_DIR"] = self.state          # always: the live hub is never touched
        os.environ["HUB_CONFIG"] = os.path.join(self.tmp, "hub.json")
        os.environ.pop("HUB_SESSION", None)
        self.addCleanup(self.restore)
        self.pkg = package(os.path.join(self.tmp, "pkg"))
        self.hub = FakeHub(self.state)
        self.old = (sp.hub_run, sp.WAIT, sp.PROFILE_WAIT, sp.CATALOG)
        sp.hub_run, sp.WAIT, sp.PROFILE_WAIT = self.hub, 2, 2
        sp.CATALOG = os.path.join(self.tmp, "specialists.json")
        with open(sp.CATALOG, "w", encoding="utf-8") as f:
            json.dump([{"name": "analyst", "repo": self.pkg, "version": "0.1.0"}], f)
        self.addCleanup(self.unpatch)

    def restore(self):
        for k, v in self.saved.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)

    def unpatch(self):
        sp.hub_run, sp.WAIT, sp.PROFILE_WAIT, sp.CATALOG = self.old

    def run_cli(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            sp.main(list(argv))
        return out.getvalue()

    def fails(self, *argv):
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as e:
            sp.main(list(argv))
        return str(e.exception)

    def install(self, *extra):
        return self.run_cli("install", "analyst", "--cwd", os.path.join(self.tmp, "work"), *extra)

    def state_file(self):
        with open(os.path.join(self.state, "specialists", "state.json"), encoding="utf-8") as f:
            return json.load(f)

    def sends(self, to=None):
        return [c for c in self.hub.calls if c[:1] == ("send",) and (to is None or c[1] == to)]

    def ask_text(self, agent, prev=None):
        """The whole message that asks an agent to take its profile; prev: the copy of its file made in this run."""
        saved = f"; your previous agent file is saved at {prev}, so the change can be undone" if prev else ""
        return (f"Specialists catalog: `specialists update` was run for you by the hub or the owner{saved}. Replace the "
                f"whole content of your agent file ($HUB_AGENT_FILE) with the content of {sp.profile_path(agent)}, "
                f"exactly, byte for byte, nothing added or removed. Then reply \"done\". A line you need is missing from "
                f"the new file: still replace it, and name the line in your reply. The catalog checks the file and "
                f"restarts you with it.")

    def written_outside_own_folder(self):
        """Files the plugin wrote in the state folder outside <state>/specialists (the fake agent's own file excluded)."""
        found = []
        for dirpath, _dirs, files in os.walk(self.state):
            for f in files:
                rel = os.path.relpath(os.path.join(dirpath, f), self.state)
                if not rel.startswith("specialists") and not rel.startswith("agents"):
                    found.append(rel)
        return found


class Check(Base):
    def test_good_package_passes(self):
        man, bad = sp.check(self.pkg, 1)
        self.assertEqual((man["name"], bad), ("analyst", []))

    def test_missing_fields_are_named(self):
        broken = {k: v for k, v in MAN.items() if k not in ("why", "icon", "agent")}
        pkg = package(os.path.join(self.tmp, "p2"), man={**broken, "kind": "plugin"}, claude=None)
        bad = "\n".join(sp.check(pkg, 1)[1])
        for word in ("specialist", "why", "icon", "agent", "CLAUDE.md"):
            self.assertIn(word, bad)

    def test_agent_block_details(self):
        man = {**MAN, "agent": {"cwd": "", "cases": "evals/none.md", "tools": {"need": []}}}
        bad = "\n".join(sp.check(package(os.path.join(self.tmp, "p3"), man=man), 1)[1])
        for word in ("agent.cwd", "evals/none.md", "agent.tools"):
            self.assertIn(word, bad)

    def test_hub_version_must_fit(self):
        bad = sp.check(package(os.path.join(self.tmp, "p4"), man={**MAN, "hub": "^2"}), 1)[1]
        self.assertTrue(any("does not fit" in b for b in bad), bad)
        self.assertEqual(sp.check(package(os.path.join(self.tmp, "p5"), man={**MAN, "hub": "^1.15"}), 1)[1], [])

    def test_leaks_are_caught(self):
        extra = {"notes/a.md": "see /Users/someone/x\n", "notes/b.md": "on OneDrive\n", "notes/c.md": "as in m12345\n",
                 "notes/d.md": "token: abcdefghijklmnopqrstuvwxyz\n"}
        bad = "\n".join(sp.check(package(os.path.join(self.tmp, "p6"), extra=extra), 1)[1])
        for word in ("personal path", "cloud drive", "task or message number", "key or token"):
            self.assertIn(word, bad)

    def test_bad_manifest(self):
        root = os.path.join(self.tmp, "p7")
        os.makedirs(root)
        self.assertEqual(sp.check(root, 1)[1], ["no hub-plugin.json"])
        with open(os.path.join(root, "hub-plugin.json"), "w", encoding="utf-8") as f:
            f.write("[]")
        self.assertEqual(sp.check(root, 1)[1], ["hub-plugin.json is not a JSON object"])

    def test_rejected_package_installs_nothing(self):
        package(self.pkg, man={**MAN, "kind": "plugin"})
        self.assertIn("rejected", self.fails("install", "analyst"))
        self.assertFalse([c for c in self.hub.calls if c[:2] == ("session", "new")])


class Install(Base):
    def test_agent_gets_its_profile_and_is_verified(self):
        out = self.install()
        self.assertIn("Installed: analyst (analyst 0.1.0)", out)
        self.assertIn("matches the package profile", out)
        rec = self.state_file()["installed"]["analyst"]
        self.assertEqual(rec["profile"], "ok")
        self.assertEqual(rec["agent_file"], self.hub.agent_file("analyst"))
        text = pathlib.Path(rec["agent_file"]).read_text(encoding="utf-8")
        self.assertIn(rec["agent_file"], text)                         # placeholders filled
        self.assertIn(os.path.join(self.tmp, "work"), text)
        self.assertIn(("session", "reload", "analyst"), self.hub.calls)
        new = next(c for c in self.hub.calls if c[:2] == ("session", "new"))
        self.assertIn("--agent", new)

    def test_install_message_names_no_previous_file(self):
        self.install()
        self.assertEqual(self.sends("analyst"), [("send", "analyst", self.ask_text("analyst"))])

    def test_install_ignores_an_old_copy_on_disk(self):
        sp.write(sp.profile_path("analyst", ".prev"), "left from an earlier install\n")
        self.install()
        self.assertEqual(self.sends("analyst"), [("send", "analyst", self.ask_text("analyst"))])

    def test_plugin_writes_only_its_own_folder(self):
        self.install()
        self.assertEqual(self.written_outside_own_folder(), [])
        self.assertFalse(os.path.exists(os.environ["HUB_CONFIG"]))     # hub.json untouched

    def test_agent_did_not_write_its_file(self):
        self.hub.obey = False
        out = self.install()
        self.assertIn("NOT READY", out)
        self.assertIn("profile pending: specialists verify analyst", out)
        self.assertEqual(self.state_file()["installed"]["analyst"]["profile"], "pending")
        self.assertNotIn(("session", "reload", "analyst"), self.hub.calls)

    def test_no_notify_prints_instead_of_sending(self):
        out = self.install("--no-notify")
        self.assertIn("[message to analyst, not sent]", out)
        self.assertEqual(self.sends(), [])
        self.assertEqual(self.state_file()["installed"]["analyst"]["profile"], "pending")

    def test_tools_are_asked_and_missing_named(self):
        out = self.install()
        grants = [c for c in self.hub.calls if c[:2] == ("tools", "grant")]
        self.assertEqual(grants, [("tools", "grant", "analyst", "research"),
                                  ("tools", "grant", "analyst", "web-search@my-skills")])
        self.assertIn("(risky: waits for the owner's yes)", out)
        self.assertIn("Not in this hub's catalog", out)
        self.assertEqual(self.state_file()["installed"]["analyst"]["tools"]["missing"], ["nope"])

    def test_tools_none(self):
        self.install("--tools", "none")
        self.assertFalse([c for c in self.hub.calls if c[:2] == ("tools", "grant")])

    def test_name_taken(self):
        self.install()
        self.assertIn("is taken", self.fails("install", "analyst"))
        self.hub.sessions["writer"] = {"state": "idle", "session_id": "sid-writer"}
        self.assertIn("--name <other>", self.fails("install", "analyst", "--name", "writer"))

    def test_other_name(self):
        out = self.install("--name", "analyst-2")
        self.assertIn("Installed: analyst-2", out)
        self.assertIn("analyst-2", self.state_file()["installed"])

    def test_only_hub_or_owner(self):
        self.hub.sessions["worker"] = {"state": "busy", "session_id": "sid-w", "kind": "work"}
        os.environ["HUB_SESSION"] = "worker"
        self.assertIn("only the hub or the owner", self.fails("install", "analyst"))
        self.hub.sessions["hub"] = {"state": "idle", "session_id": "sid-h", "kind": "hub"}
        os.environ["HUB_SESSION"] = "hub"
        self.assertIn("Installed", self.install())

    def test_not_in_catalog(self):
        self.assertIn("is not in the catalog", self.fails("install", "nobody"))

    def test_package_plugins_are_a_hint_only(self):
        package(self.pkg, extra={".claude-plugin/marketplace.json": json.dumps(
            {"name": "m", "plugins": [{"name": "analyst-skills", "source": "./plugins/a"}]})})
        out = self.install()
        self.assertIn("hub tools import set", out)
        self.assertIn("analyst-skills", out)
        self.assertFalse([c for c in self.hub.calls if c[:3] == ("tools", "import", "set")])
        self.assertFalse(os.path.exists(os.environ["HUB_CONFIG"]))

    def test_busy_agent_is_not_reloaded(self):
        def hub(*args, _orig=self.hub):
            code, out = _orig(*args)
            if args[:2] == ("session", "new"):
                _orig.sessions[args[2]]["state"] = "busy"
            return code, out
        sp.hub_run = hub
        out = self.install()
        self.assertIn("is still in a turn", out)
        self.assertNotIn(("session", "reload", "analyst"), self.hub.calls)


class Verify(Base):
    def test_verify_after_the_agent_wrote_late(self):
        self.hub.obey = False
        self.install()
        rec = self.state_file()["installed"]["analyst"]
        self.assertIn("does not match", self.fails("verify", "analyst"))
        os.makedirs(os.path.dirname(rec["agent_file"]), exist_ok=True)
        text = pathlib.Path(rec["profile_file"]).read_text(encoding="utf-8")
        with open(rec["agent_file"], "w", encoding="utf-8", newline="") as f:
            f.write(text.replace("\n", "  \r\n"))                      # CRLF and trailing spaces do not count
        out = self.run_cli("verify", "analyst")
        self.assertIn("matches the package profile", out)
        self.assertEqual(self.state_file()["installed"]["analyst"]["profile"], "ok")
        self.assertIn(("session", "reload", "analyst"), self.hub.calls)

    def test_mismatch_names_the_line(self):
        self.install()
        rec = self.state_file()["installed"]["analyst"]
        pathlib.Path(rec["agent_file"]).write_text("# analyst\nsomething else\n", encoding="utf-8")
        err = self.fails("verify", "analyst")
        self.assertIn("line 2", err)
        self.assertEqual(self.state_file()["installed"]["analyst"]["profile"], "pending")

    def test_missing_agent_file(self):
        self.hub.obey = False
        self.install()
        self.assertIn("the agent file is missing", self.fails("verify", "analyst"))

    def test_trial_has_nothing_to_verify(self):
        self.run_cli("install", "analyst", "--trial")
        self.assertIn("nothing to verify", self.run_cli("verify", "analyst"))


class Trial(Base):
    def test_trial_is_a_plain_session_with_claude_md_in_its_folder(self):
        out = self.run_cli("install", "analyst", "--trial")
        self.assertIn("trial: remove with specialists remove analyst", out)
        rec = self.state_file()["installed"]["analyst"]
        self.assertTrue(rec["trial"])
        self.assertEqual(rec["cwd"], os.path.join(self.state, "specialists", "trial", "analyst"))
        self.assertTrue(os.path.isfile(os.path.join(rec["cwd"], "CLAUDE.md")))
        new = next(c for c in self.hub.calls if c[:2] == ("session", "new"))
        self.assertNotIn("--agent", new)
        self.assertEqual(self.sends("analyst"), [])

    def test_trial_into_a_folder_with_claude_md_is_refused(self):
        cwd = os.path.join(self.tmp, "mine")
        os.makedirs(cwd)
        pathlib.Path(cwd, "CLAUDE.md").write_text("mine\n", encoding="utf-8")
        self.assertIn("already has a CLAUDE.md", self.fails("install", "analyst", "--trial", "--cwd", cwd))

    def test_remove_trial(self):
        self.run_cli("install", "analyst", "--trial")
        out = self.run_cli("remove", "analyst")
        self.assertIn("Trial analyst removed", out)
        self.assertIn(("session", "close", "analyst"), self.hub.calls)
        self.assertEqual(self.hub.sessions["analyst"]["state"], "removed")
        self.assertEqual(self.state_file()["installed"], {})

    def test_remove_trial_still_handing_over(self):
        self.run_cli("install", "analyst", "--trial")
        self.hub.close_to = "busy"
        self.assertIn("still handing over", self.fails("remove", "analyst"))
        self.assertIn("analyst", self.state_file()["installed"])

    def test_remove_trial_refused_asks_the_hub(self):
        self.run_cli("install", "analyst", "--trial")
        self.hub.remove_refused = True
        out = self.run_cli("remove", "analyst")
        self.assertIn("Record analyst removed", out)
        self.assertTrue(self.sends("hub"))


class UpdateRemove(Base):
    def setUp(self):
        super().setUp()
        commit(self.pkg)

    def test_same_version(self):
        self.install()
        self.assertIn("is the latest", self.run_cli("update", "analyst"))

    def test_update_hands_the_new_profile_and_keeps_local_sections(self):
        self.install()
        rec = self.state_file()["installed"]["analyst"]
        old = pathlib.Path(rec["agent_file"]).read_text(encoding="utf-8")
        local = f"{sp.LOCAL_OPEN}\nmy own line\n{sp.LOCAL_CLOSE}"
        pathlib.Path(rec["agent_file"]).write_text(old + "\n## Notes\n" + local + "\n", encoding="utf-8")
        package(self.pkg, man={**MAN, "version": "0.2.0"}, claude=CLAUDE + "\n## Notes\nnew text\n\n## End\nx\n")
        commit(self.pkg, "0.2.0")
        out = self.run_cli("update", "analyst")
        self.assertIn("analyst: 0.1.0 -> 0.2.0", out)
        self.assertIn("Local sections carried over", out)
        rec = self.state_file()["installed"]["analyst"]
        self.assertEqual((rec["version"], rec["profile"]), ("0.2.0", "ok"))
        text = pathlib.Path(rec["agent_file"]).read_text(encoding="utf-8")
        self.assertIn("new text", text)
        self.assertLess(text.index("my own line"), text.index("## End"))   # stays in its section
        self.assertTrue(os.path.isfile(sp.profile_path("analyst", ".prev")))

    def test_update_message_says_who_ran_it_and_where_the_previous_file_is(self):
        self.install()
        path = pathlib.Path(self.state_file()["installed"]["analyst"]["agent_file"])
        path.write_text(path.read_text(encoding="utf-8") + "a line of the agent's own\n", encoding="utf-8")
        old = path.read_text(encoding="utf-8")
        package(self.pkg, man={**MAN, "version": "0.2.0"})
        commit(self.pkg, "0.2.0")
        self.hub.calls.clear()
        self.run_cli("update", "analyst")
        prev = sp.profile_path("analyst", ".prev")
        self.assertEqual(self.sends("analyst"), [("send", "analyst", self.ask_text("analyst", prev))])
        self.assertEqual(pathlib.Path(prev).read_text(encoding="utf-8"), old)

    def test_update_without_a_copy_names_no_previous_file(self):
        self.install()
        os.remove(self.state_file()["installed"]["analyst"]["agent_file"])   # nothing to copy in this run
        sp.write(sp.profile_path("analyst", ".prev"), "left from an earlier update\n")
        package(self.pkg, man={**MAN, "version": "0.2.0"})
        commit(self.pkg, "0.2.0")
        self.hub.calls.clear()
        self.run_cli("update", "analyst")
        self.assertEqual(self.sends("analyst"), [("send", "analyst", self.ask_text("analyst"))])

    def test_update_keeps_the_local_head_block_at_the_top(self):
        self.install()
        rec = self.state_file()["installed"]["analyst"]
        path = pathlib.Path(rec["agent_file"])
        local = lambda t: f"{sp.LOCAL_OPEN}\n{t}\n{sp.LOCAL_CLOSE}"   # noqa: E731
        path.write_text(f"# analyst\n\n{local('head after title')}\n\n## Notes\nold\n\n{local('in notes')}\n\n## End\nx\n",
                        encoding="utf-8")
        package(self.pkg, man={**MAN, "version": "0.2.0"}, claude=CLAUDE + "\n## Notes\nnew text\n\n## End\nx\n")
        commit(self.pkg, "0.2.0")
        self.run_cli("update", "analyst")
        text = path.read_text(encoding="utf-8")
        i = {k: text.index(k) for k in ("# analyst", "head after title", "## Notes", "in notes", "## End")}
        self.assertLess(i["# analyst"], i["head after title"])
        self.assertLess(i["head after title"], i["## Notes"])          # the head block stays before the first "## "
        self.assertLess(i["## Notes"], i["in notes"])
        self.assertLess(i["in notes"], i["## End"])                    # a block inside a section stays there
        self.assertEqual(text.count("head after title"), 1)

    def test_update_keeps_a_block_before_the_title_first(self):
        self.install()
        path = pathlib.Path(self.state_file()["installed"]["analyst"]["agent_file"])
        path.write_text(f"{sp.LOCAL_OPEN}\npath line\n{sp.LOCAL_CLOSE}\n\n# analyst\n\n## Notes\nold\n", encoding="utf-8")
        package(self.pkg, man={**MAN, "version": "0.2.0"}, claude=CLAUDE + "\n## Notes\nnew text\n")
        commit(self.pkg, "0.2.0")
        self.run_cli("update", "analyst")
        text = path.read_text(encoding="utf-8")
        self.assertEqual(text.index(sp.LOCAL_OPEN), 0)
        self.assertLess(text.index("path line"), text.index("# analyst"))

    def test_update_finds_a_section_the_core_pinned(self):
        """The core marks a pinned section "## 📌 Notes"; the package says "## Notes": the block stays in it, not at the end."""
        self.install()
        path = pathlib.Path(self.state_file()["installed"]["analyst"]["agent_file"])
        path.write_text(f"# analyst\n\n## 📌 Notes\nold\n\n{sp.LOCAL_OPEN}\nin notes\n{sp.LOCAL_CLOSE}\n\n## End\nx\n",
                        encoding="utf-8")
        package(self.pkg, man={**MAN, "version": "0.2.0"}, claude=CLAUDE + "\n## Notes\nnew text\n\n## End\nx\n")
        commit(self.pkg, "0.2.0")
        self.run_cli("update", "analyst")
        text = path.read_text(encoding="utf-8")
        self.assertLess(text.index("in notes"), text.index("## End"))

    def test_carry_local_twice_keeps_each_block_once(self):
        """Two updates in a row bring as many blocks as the agent had, in the same order; a block the agent file has twice,
        or one already in the new profile, is not added again."""
        block = lambda t: f"{sp.LOCAL_OPEN}\n{t}\n{sp.LOCAL_CLOSE}"   # noqa: E731
        pkg = "# analyst\n\n## Notes\nnew text\n\n## End\nx\n"
        agent = (f"# analyst\n\n## 📌 Notes\nold\n\n{block('a')}\n\n{block('b')}\n\n## Gone\n{block('c')}\n\n"
                 f"## End\nx\n\n{block('a')}\n")
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        path = os.path.join(d, "CLAUDE.md")
        pathlib.Path(path).write_text(agent, encoding="utf-8")
        for _ in range(2):
            body, carried = sp.carry_local(pkg, path)
            self.assertTrue(carried)
            pathlib.Path(path).write_text(body, encoding="utf-8")
        self.assertEqual([b for _, b in sp.local_blocks(body)], [block("a"), block("b"), block("c")])
        self.assertLess(body.index(block("b")), body.index("## End"))
        body, _ = sp.carry_local(pkg + "\n" + block("b") + "\n", path)   # the package itself already has block b
        self.assertEqual(body.count(block("b")), 1)

    def test_update_asks_new_tools(self):
        self.install("--tools", "none")
        tools = {"need": [{"id": "research", "why": "x"}, {"id": "brand-new", "why": "y"}], "optional": []}
        package(self.pkg, man={**MAN, "version": "0.2.0", "agent": {**MAN["agent"], "tools": tools}})
        commit(self.pkg, "0.2.0")
        self.hub.calls.clear()
        out = self.run_cli("update", "analyst")
        self.assertIn("New tools of the package", out)          # only tools new to the package, not ones skipped earlier
        self.assertIn("brand-new", out)
        self.assertNotIn(("tools", "grant", "analyst", "research"), self.hub.calls)

    def test_update_trial_rewrites_its_claude_md(self):
        self.run_cli("install", "analyst", "--trial")
        package(self.pkg, man={**MAN, "version": "0.2.0"}, claude=CLAUDE + "v2\n")
        commit(self.pkg, "0.2.0")
        out = self.run_cli("update", "analyst")
        self.assertIn("CLAUDE.md of the trial session rewritten", out)
        rec = self.state_file()["installed"]["analyst"]
        self.assertIn("v2", pathlib.Path(rec["agent_file"]).read_text(encoding="utf-8"))

    def test_remove_agent_asks_the_hub_and_keeps_the_file(self):
        self.install()
        rec = self.state_file()["installed"]["analyst"]
        out = self.run_cli("remove", "analyst")
        self.assertIn("Record analyst removed", out)
        self.assertTrue(os.path.isfile(rec["agent_file"]))
        self.assertFalse(os.path.exists(sp.profile_path("analyst")))
        self.assertIn("Remove agent analyst", self.sends("hub")[0][2])
        self.assertNotIn(("session", "remove", "analyst"), self.hub.calls)

    def test_remove_unknown(self):
        self.assertIn("is not installed", self.fails("remove", "analyst"))


class PackageFolder(Base):
    """<state>/specialists/packages/<agent> is the package's own marketplace folder (skills, assets) that sessions point at:
    install and update put the package of the right version there, whole and atomically."""

    def setUp(self):
        super().setUp()
        package(self.pkg, extra={"plugins/analyst/skills/a.md": "skill v1\n", "ux.md": "old only\n"})
        commit(self.pkg, "0.1.0")
        self.folder = os.path.join(sp.own_dir(), "packages", "analyst")

    def release(self, version="0.2.0", claude=CLAUDE, extra=None, drop=()):
        for d in drop:
            os.remove(os.path.join(self.pkg, d))
        package(self.pkg, man={**MAN, "version": version}, claude=claude, extra=extra)
        commit(self.pkg, version)

    def text(self, rel):
        return pathlib.Path(self.folder, rel).read_text(encoding="utf-8")

    def leftovers(self):
        return sorted(x for x in os.listdir(os.path.dirname(self.folder)) if x != "analyst")

    def test_install_puts_the_package_there_without_git(self):
        self.install()
        self.assertEqual(self.text("plugins/analyst/skills/a.md"), "skill v1\n")
        self.assertTrue(os.path.isfile(os.path.join(self.folder, "hub-plugin.json")))
        self.assertFalse(os.path.exists(os.path.join(self.folder, ".git")))
        self.assertEqual(self.leftovers(), [])

    def test_a_trial_has_no_package_folder(self):
        self.run_cli("install", "analyst", "--trial")
        self.assertFalse(os.path.exists(self.folder))

    def test_update_replaces_the_folder_with_the_new_version(self):
        self.install()
        self.release(extra={"plugins/analyst/skills/a.md": "skill v2\n", "ux-flows.md": "new file\n"}, drop=["ux.md"])
        self.run_cli("update", "analyst")
        self.assertEqual(self.text("plugins/analyst/skills/a.md"), "skill v2\n")
        self.assertEqual(self.text("ux-flows.md"), "new file\n")
        self.assertFalse(os.path.exists(os.path.join(self.folder, "ux.md")))   # removed upstream: gone here too
        self.assertEqual(json.loads(self.text("hub-plugin.json"))["version"], "0.2.0")
        self.assertEqual(self.leftovers(), [])

    def test_update_carries_local_blocks_of_markdown_files(self):
        self.install()
        local = f"{sp.LOCAL_OPEN}\nmy own line\n{sp.LOCAL_CLOSE}"
        pathlib.Path(self.folder, "CLAUDE.md").write_text(CLAUDE + "\n## Notes\nold\n\n" + local + "\n", encoding="utf-8")
        self.release(claude=CLAUDE + "\n## Notes\nnew text\n\n## End\nx\n")
        self.run_cli("update", "analyst")
        text = self.text("CLAUDE.md")
        self.assertIn("new text", text)
        self.assertEqual(text.count("my own line"), 1)
        self.assertLess(text.index("my own line"), text.index("## End"))

    def broken_swap(self, step):
        """os.replace fails at one step: "out" (the old folder cannot be moved aside, a session holds it) or "in" (the new
        one cannot take its place)."""
        real = os.replace

        def flaky(a, b, *x, **k):
            name = os.path.basename(a)
            if (step == "out" and name == "analyst") or (step == "in" and name.endswith(".new")):
                raise PermissionError("held by a session")
            return real(a, b, *x, **k)
        os.replace = flaky
        self.addCleanup(setattr, os, "replace", real)
        return real

    def test_a_failed_swap_leaves_the_old_folder_whole(self):
        for step in ("out", "in"):
            with self.subTest(step=step):
                self.setUp()
                self.install()
                self.release(extra={"plugins/analyst/skills/a.md": "skill v2\n"})
                real = self.broken_swap(step)
                try:
                    out = self.run_cli("update", "analyst")
                finally:
                    os.replace = real
                self.assertEqual(self.text("plugins/analyst/skills/a.md"), "skill v1\n")   # the old folder is intact
                self.assertTrue(os.path.isfile(os.path.join(self.folder, "ux.md")))
                self.assertEqual(self.leftovers(), [])                                      # no half-built folder left
                self.assertIn("package folder NOT updated", out)
                self.assertEqual(self.state_file()["installed"]["analyst"]["version"], "0.2.0")   # the profile did move on
                out = self.run_cli("update", "analyst")                                     # retried by the next update
                self.assertNotIn("NOT updated", out)
                self.assertEqual(self.text("plugins/analyst/skills/a.md"), "skill v2\n")

    def test_a_folder_that_fell_behind_is_healed_by_update_without_touching_the_agent(self):
        self.install()
        self.release(extra={"plugins/analyst/skills/a.md": "skill v2\n"})
        st = self.state_file()
        st["installed"]["analyst"].update(version="0.2.0")      # the record says 0.2.0, the folder still has 0.1.0
        st["installed"]["analyst"].pop("folder", None)
        sp.save_state(st)
        self.hub.calls.clear()
        out = self.run_cli("update", "analyst")
        self.assertIn("package folder", out)
        self.assertEqual(self.text("plugins/analyst/skills/a.md"), "skill v2\n")
        self.assertEqual([c for c in self.hub.calls if c[:2] == ("session", "reload")], [])
        self.assertEqual(self.sends("analyst"), [])
        self.assertIn("is the latest", self.run_cli("update", "analyst"))

    def test_up_to_date_folder_stays_untouched(self):
        self.install()
        marker = pathlib.Path(self.folder, "mine.txt")
        marker.write_text("x", encoding="utf-8")
        self.assertIn("is the latest", self.run_cli("update", "analyst"))
        self.assertTrue(marker.exists())


class Adopt(Base):
    def setUp(self):
        super().setUp()
        commit(self.pkg)
        self.hub.sessions["designer"] = {"state": "idle", "session_id": "sid-designer", "kind": "work", "role": "agent"}
        os.makedirs(os.path.dirname(self.hub.agent_file("designer")))
        pathlib.Path(self.hub.agent_file("designer")).write_text("# designer by hand\n", encoding="utf-8")

    def test_adopt_records_and_leaves_the_file(self):
        out = self.run_cli("adopt", "designer", "analyst")
        self.assertIn("is now under the catalog", out)
        rec = self.state_file()["installed"]["designer"]
        self.assertTrue(rec["adopted"])
        self.assertEqual(pathlib.Path(rec["agent_file"]).read_text(encoding="utf-8"), "# designer by hand\n")
        self.assertEqual(self.sends(), [])
        self.assertIn("nothing to verify", self.run_cli("verify", "designer"))

    def test_adopt_refusals(self):
        self.assertIn("no session", self.fails("adopt", "ghost", "analyst"))
        self.hub.sessions["plain"] = {"state": "idle", "session_id": "sid-plain", "role": "worker"}
        self.assertIn("is not an agent", self.fails("adopt", "plain", "analyst"))
        self.hub.sessions["bare"] = {"state": "idle", "session_id": "sid-bare", "role": "agent"}
        self.assertIn("no agent file", self.fails("adopt", "bare", "analyst"))
        self.run_cli("adopt", "designer", "analyst")
        self.assertIn("is already installed", self.fails("adopt", "designer", "analyst"))

    def test_adopted_agent_updates_through_its_profile(self):
        self.run_cli("adopt", "designer", "analyst")
        package(self.pkg, man={**MAN, "version": "0.2.0"})
        commit(self.pkg, "0.2.0")
        out = self.run_cli("update", "designer")
        self.assertIn("designer: 0.1.0 -> 0.2.0", out)
        self.assertEqual(self.state_file()["installed"]["designer"]["profile"], "ok")
        self.assertEqual(pathlib.Path(sp.profile_path("designer", ".prev")).read_text(encoding="utf-8"),
                         "# designer by hand\n")


def head(root):
    return subprocess.run(["git", "-C", root, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()


class Pinned(Base):
    """The catalog pins every package to a full commit: install and update take exactly that commit."""

    def setUp(self):
        super().setUp()
        package(self.pkg, claude=CLAUDE + "first\n")
        commit(self.pkg, "first")
        self.first = head(self.pkg)
        package(self.pkg, man=dict(MAN, version="0.2.0"), claude=CLAUDE + "second\n")
        commit(self.pkg, "second")
        self.second = head(self.pkg)

    def pin(self, sha):
        with open(sp.CATALOG, "w", encoding="utf-8") as f:
            json.dump([{"name": "analyst", "repo": self.pkg, "version": "0.1.0", "commit": sha}], f)

    def test_install_takes_the_pinned_commit_not_the_head(self):
        self.pin(self.first)
        self.install()
        rec = self.state_file()["installed"]["analyst"]
        self.assertEqual(rec["version"], "0.1.0")
        self.assertEqual(rec["commit"], self.first)
        self.assertIn("first", pathlib.Path(self.hub.agent_file("analyst")).read_text(encoding="utf-8"))

    def test_a_pin_that_is_not_a_full_sha_is_refused(self):
        for bad in ("main", "90516c9", "HEAD", self.first[:12]):
            self.pin(bad)
            self.assertIn("full commit sha", self.fails("install", "analyst", "--cwd", os.path.join(self.tmp, "w")))
        self.assertEqual(self.hub.sessions, {})

    def test_a_pin_missing_in_the_repo_installs_nothing(self):
        self.pin("0" * 40)
        self.assertIn("cannot fetch package", self.fails("install", "analyst", "--cwd", os.path.join(self.tmp, "w")))
        self.assertEqual(self.hub.sessions, {})

    def test_update_moves_to_the_new_pin_even_when_the_version_is_the_same(self):
        self.pin(self.first)
        self.install()
        package(self.pkg, man=dict(MAN, version="0.1.0"), claude=CLAUDE + "third\n")   # the same version, other profile
        commit(self.pkg, "third")
        third = head(self.pkg)
        self.assertIn("is the latest", self.run_cli("update", "analyst"))
        self.pin(third)
        out = self.run_cli("update", "analyst")
        self.assertNotIn("is the latest", out)
        self.assertEqual(self.state_file()["installed"]["analyst"]["commit"], third)
        self.assertIn("third", pathlib.Path(self.hub.agent_file("analyst")).read_text(encoding="utf-8"))
        self.assertIn("is the latest", self.run_cli("update", "analyst"))

    def test_update_does_not_run_past_the_pin(self):
        self.pin(self.first)
        self.install()
        out = self.run_cli("update", "analyst")   # the repo head is 0.2.0, the pin still the first commit
        self.assertIn("is the latest", out)
        self.assertEqual(self.state_file()["installed"]["analyst"]["version"], "0.1.0")

    def test_update_follows_the_catalog_when_it_moves_the_package(self):
        self.pin(self.first)
        self.install()
        moved = package(os.path.join(self.tmp, "public-analyst"), man=dict(MAN, version="0.3.0"), claude=CLAUDE + "moved\n")
        commit(moved, "moved one")
        pin = head(moved)
        package(moved, man=dict(MAN, version="0.4.0"), claude=CLAUDE + "past the pin\n")
        commit(moved, "past the pin")   # the new repo's head: update must not run past the catalog's pin
        with open(sp.CATALOG, "w", encoding="utf-8") as f:
            json.dump([{"name": "analyst", "repo": moved, "version": "0.3.0", "commit": pin}], f)
        out = self.run_cli("update", "analyst")
        self.assertNotIn("is the latest", out)
        rec = self.state_file()["installed"]["analyst"]
        self.assertEqual((rec["repo"], rec["commit"], rec["version"]), (moved, pin, "0.3.0"))
        self.assertIn("moved", pathlib.Path(rec["profile_file"]).read_text(encoding="utf-8"))
        self.assertIn("is the latest", self.run_cli("update", "analyst"))

    def test_update_never_takes_the_old_repo_head_when_the_catalog_moved(self):
        self.pin(self.first)
        self.install()
        with open(sp.CATALOG, "w", encoding="utf-8") as f:   # moved to a repo that cannot be reached
            json.dump([{"name": "analyst", "repo": os.path.join(self.tmp, "gone"), "version": "0.9.0", "commit": "1" * 40}], f)
        self.assertIn("cannot fetch package", self.fails("update", "analyst"))
        rec = self.state_file()["installed"]["analyst"]
        self.assertEqual((rec["commit"], rec["version"]), (self.first, "0.1.0"))

    def test_a_package_installed_from_its_own_address_keeps_it(self):
        self.pin(self.first)
        self.run_cli("install", self.pkg, "--cwd", os.path.join(self.tmp, "work"))   # a folder, not the catalog entry
        rec = self.state_file()["installed"]["analyst"]
        self.assertEqual((rec["source"], rec["commit"]), ("own", self.second))   # its own head: no catalog pin
        with open(sp.CATALOG, "w", encoding="utf-8") as f:
            json.dump([{"name": "analyst", "repo": os.path.join(self.tmp, "gone"), "version": "0.9.0", "commit": "1" * 40}], f)
        self.assertIn("is the latest", self.run_cli("update", "analyst"))
        self.assertEqual(self.state_file()["installed"]["analyst"]["repo"], self.pkg)

    def drop_from_catalog(self):
        """The catalog stays readable but no longer holds the package (another one is listed)."""
        with open(sp.CATALOG, "w", encoding="utf-8") as f:
            json.dump([{"name": "writer", "repo": os.path.join(self.tmp, "writer"), "version": "0.1.0", "commit": "2" * 40}], f)

    def test_update_refuses_a_package_the_catalog_no_longer_holds(self):
        self.pin(self.first)
        self.install()
        self.drop_from_catalog()
        calls = self.git_calls(lambda: self.assertIn("no longer in the catalog", self.fails("update", "analyst")))
        self.assertEqual([c for c in calls if any(x in c for x in ("clone", "fetch"))], [])   # nothing is taken from the old repo
        msg = self.fails("update", "analyst")
        self.assertIn("specialists remove analyst", msg)
        self.assertIn("specialists adopt analyst", msg)
        rec = self.state_file()["installed"]["analyst"]
        self.assertEqual((rec["commit"], rec["version"], rec["repo"]), (self.first, "0.1.0", self.pkg))

    def go_blind(self, kind):
        """The two ways the catalog says nothing: the file is gone, or it lists nothing."""
        if kind == "unreadable":
            os.remove(sp.CATALOG)
        else:
            pathlib.Path(sp.CATALOG).write_text("[]", encoding="utf-8")

    def installed_first(self):
        self.pin(self.first)
        self.install()

    def stays_on_the_installed_commit(self, kind):
        self.installed_first()
        self.go_blind(kind)
        out = self.run_cli("update", "analyst")
        self.assertNotIn("no longer in the catalog", out)    # cannot tell: not a dropped package
        self.assertIn("is the latest", out)

    def never_takes_the_head(self, kind):
        self.installed_first()
        self.go_blind(kind)
        self.assertEqual(head(self.pkg), self.second)   # the head is 0.2.0, the installed commit 0.1.0
        calls = self.git_calls(lambda: self.run_cli("update", "analyst"))
        self.assertEqual([c for c in calls if "clone" in c], [])
        rec = self.state_file()["installed"]["analyst"]
        self.assertEqual((rec["commit"], rec["version"]), (self.first, "0.1.0"))

    def refuses_without_a_commit(self, kind):
        self.installed_first()
        path = os.path.join(self.state, "specialists", "state.json")
        data = json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
        del data["installed"]["analyst"]["commit"]   # installed by a version that did not record it
        pathlib.Path(path).write_text(json.dumps(data), encoding="utf-8")
        self.go_blind(kind)
        said = []
        calls = self.git_calls(lambda: said.append(self.fails("update", "analyst")))
        self.assertIn("not updating without a pin", said[0])
        self.assertEqual([c for c in calls if "clone" in c or "fetch" in c], [])
        rec = self.state_file()["installed"]["analyst"]
        self.assertEqual((rec.get("commit"), rec["version"]), (None, "0.1.0"))

    def test_an_unreadable_catalog_is_not_a_dropped_package(self):
        self.stays_on_the_installed_commit("unreadable")

    def test_an_empty_catalog_is_not_a_dropped_package(self):
        self.stays_on_the_installed_commit("empty")

    def test_update_never_takes_the_repo_head_when_the_catalog_is_unreadable(self):
        self.never_takes_the_head("unreadable")

    def test_update_never_takes_the_repo_head_when_the_catalog_is_empty(self):
        self.never_takes_the_head("empty")

    def test_update_refuses_without_a_recorded_commit_when_the_catalog_is_unreadable(self):
        self.refuses_without_a_commit("unreadable")

    def test_update_refuses_without_a_recorded_commit_when_the_catalog_is_empty(self):
        self.refuses_without_a_commit("empty")

    def test_an_own_package_is_updated_without_a_catalog(self):
        self.pin(self.first)
        self.run_cli("install", self.pkg, "--cwd", os.path.join(self.tmp, "work"))
        os.remove(sp.CATALOG)
        self.assertIn("is the latest", self.run_cli("update", "analyst"))

    def test_an_own_package_stays_when_the_catalog_drops_the_name(self):
        self.pin(self.first)
        self.run_cli("install", self.pkg, "--cwd", os.path.join(self.tmp, "work"))
        self.drop_from_catalog()
        self.assertIn("is the latest", self.run_cli("update", "analyst"))

    def test_adopt_records_the_pinned_commit(self):
        self.pin(self.first)
        self.hub.sessions["designer"] = {"state": "idle", "session_id": "sid-designer", "kind": "work", "role": "agent"}
        os.makedirs(os.path.dirname(self.hub.agent_file("designer")))
        pathlib.Path(self.hub.agent_file("designer")).write_text("# by hand\n", encoding="utf-8")
        self.run_cli("adopt", "designer", "analyst")
        self.assertEqual(self.state_file()["installed"]["designer"]["commit"], self.first)

    def git_calls(self, work):
        """argv of every git run while `work` goes."""
        calls, real = [], subprocess.run

        def spy(cmd, *a, **kw):
            if isinstance(cmd, (list, tuple)) and cmd and cmd[0] == "git":
                calls.append(list(cmd))
            return real(cmd, *a, **kw)
        subprocess.run = spy
        try:
            work()
        finally:
            subprocess.run = real
        return calls

    def test_the_address_always_follows_two_dashes(self):
        for sha in (self.first, ""):    # a pinned fetch and a plain clone
            self.pin(sha)
            calls = self.git_calls(lambda: sp.fetch(self.pkg, sha)[1] and shutil.rmtree(sp.fetch(self.pkg, sha)[1], True))
            talking = [c for c in calls if any(x in c for x in ("clone", "fetch"))]
            self.assertTrue(talking)
            for c in talking:
                src = os.path.abspath(self.pkg)
                self.assertIn(src, c)
                self.assertEqual(c[c.index(src) - 1], "--", c)

    def test_an_address_that_looks_like_an_option_is_not_an_option(self):
        marker = os.path.join(self.tmp, "ran")
        evil = f"--upload-pack=touch {marker}"
        for sha in (self.first, ""):
            with self.assertRaises(SystemExit):
                sp.fetch(evil, sha)
            self.assertFalse(os.path.exists(marker))


class Subdir(Base):
    """A package inside a git repo: `<git-url>#<subdir>` (one repo holds several packages, one folder per agent)."""

    SUB = "hub/specialists/analyst"

    def setUp(self):
        super().setUp()
        self.repo = os.path.join(self.tmp, "mono")
        os.makedirs(os.path.join(self.repo, "server"))
        pathlib.Path(self.repo, "server", "big.txt").write_text("the site, not the package\n", encoding="utf-8")
        pathlib.Path(self.repo, "hub-plugin.json").write_text("{not a package}", encoding="utf-8")   # the root is not it
        package(os.path.join(self.repo, self.SUB), claude=CLAUDE + "first\n")
        package(os.path.join(self.repo, "hub/specialists/other"), man=dict(MAN, name="other"), claude="# other\n")
        commit(self.repo, "first")
        self.first = head(self.repo)
        self.addr = f"{self.repo}#{self.SUB}"

    def pin(self, sha="", repo=None):
        with open(sp.CATALOG, "w", encoding="utf-8") as f:
            json.dump([{"name": "analyst", "repo": repo or self.addr, "version": "0.1.0", **({"commit": sha} if sha else {})}], f)

    def put(self, version, text):
        package(os.path.join(self.repo, self.SUB), man=dict(MAN, version=version), claude=CLAUDE + text)
        commit(self.repo, text)

    def install_addr(self, addr=None):
        return self.run_cli("install", addr or self.addr, "--cwd", os.path.join(self.tmp, "work"))

    def test_install_from_a_subfolder(self):
        self.install_addr()
        rec = self.state_file()["installed"]["analyst"]
        self.assertEqual((rec["version"], rec["source"], rec["repo"], rec["commit"]), ("0.1.0", "own", self.addr, self.first))
        self.assertIn("first", pathlib.Path(self.hub.agent_file("analyst")).read_text(encoding="utf-8"))

    def test_the_package_folder_holds_the_subfolder_only(self):
        self.install_addr()
        folder = os.path.join(self.state, "specialists", "packages", "analyst")
        self.assertTrue(os.path.isfile(os.path.join(folder, "hub-plugin.json")))
        self.assertTrue(os.path.isfile(os.path.join(folder, "CLAUDE.md")))
        self.assertFalse(os.path.exists(os.path.join(folder, "server")))
        self.assertFalse(os.path.exists(os.path.join(folder, "hub")))

    def test_update_follows_the_same_subfolder(self):
        self.install_addr()
        self.put("0.2.0", "second\n")
        self.run_cli("update", "analyst")
        rec = self.state_file()["installed"]["analyst"]
        self.assertEqual((rec["version"], rec["repo"]), ("0.2.0", self.addr))
        self.assertIn("second", pathlib.Path(self.hub.agent_file("analyst")).read_text(encoding="utf-8"))

    def test_a_change_outside_the_subfolder_is_not_an_update(self):
        self.install_addr()
        pathlib.Path(self.repo, "server", "big.txt").write_text("changed\n", encoding="utf-8")
        commit(self.repo, "site only")
        sent = len(self.sends())
        out = self.run_cli("update", "analyst")
        self.assertIn("is the latest", out)
        self.assertNotIn("package folder", out)           # the package's own files are the same: nothing to copy
        self.assertEqual(len(self.sends()), sent)

    def test_the_catalog_may_point_into_a_subfolder_and_pin_a_commit(self):
        self.put("0.2.0", "second\n")
        self.pin(self.first)
        self.run_cli("install", "analyst", "--cwd", os.path.join(self.tmp, "work"))
        rec = self.state_file()["installed"]["analyst"]
        self.assertEqual((rec["version"], rec["commit"], rec["source"]), ("0.1.0", self.first, "catalog"))
        self.pin(head(self.repo))
        self.run_cli("update", "analyst")
        self.assertEqual(self.state_file()["installed"]["analyst"]["version"], "0.2.0")

    def lean_server(self):
        """The repo served over file:// like a remote server that allows partial fetches; a big file outside the package."""
        big = os.path.join(self.repo, "server", "big.bin")
        pathlib.Path(big).write_bytes(os.urandom(300_000))
        commit(self.repo, "big site file")
        for k in ("uploadpack.allowFilter", "uploadpack.allowAnySHA1InWant"):
            subprocess.run(["git", "-C", self.repo, "config", k, "true"], check=True)
        blob = subprocess.run(["git", "-C", self.repo, "rev-parse", "HEAD:server/big.bin"], capture_output=True,
                              text=True, check=True).stdout.strip()
        return pathlib.Path(self.repo).as_uri(), blob

    def kept_clones(self, work):
        """Run `work` with the temp clones kept; the clones."""
        kept, real = [], sp.rmtree_force
        sp.rmtree_force = kept.append
        try:
            work()
        finally:
            sp.rmtree_force = real
        for d in kept:
            self.addCleanup(shutil.rmtree, d, True)
        return [os.path.join(d, "pkg") for d in kept if os.path.isdir(os.path.join(d, "pkg", ".git"))]

    def has_object(self, clone, sha):
        env = {**os.environ, "GIT_NO_LAZY_FETCH": "1"}
        return not subprocess.run(["git", "-C", clone, "cat-file", "-e", sha], capture_output=True, env=env).returncode

    def test_a_subfolder_never_downloads_the_rest_of_the_repo(self):
        url, blob = self.lean_server()
        clones = self.kept_clones(lambda: self.install_addr(f"{url}#{self.SUB}"))
        self.assertTrue(clones)
        for clone in clones:
            self.assertFalse(os.path.exists(os.path.join(clone, "server")), clone)
            self.assertFalse(self.has_object(clone, blob), clone)
        self.assertEqual(self.state_file()["installed"]["analyst"]["version"], "0.1.0")

    def test_a_pinned_subfolder_never_downloads_the_rest_of_the_repo(self):
        url, blob = self.lean_server()
        self.pin(head(self.repo), repo=f"{url}#{self.SUB}")
        clones = self.kept_clones(lambda: self.run_cli("install", "analyst", "--cwd", os.path.join(self.tmp, "work")))
        self.assertTrue(clones)
        for clone in clones:
            self.assertFalse(os.path.exists(os.path.join(clone, "server")), clone)
            self.assertFalse(self.has_object(clone, blob), clone)
        rec = self.state_file()["installed"]["analyst"]
        self.assertEqual((rec["version"], rec["commit"]), ("0.1.0", head(self.repo)))
        self.put("0.2.0", "second\n")
        self.pin(head(self.repo), repo=f"{url}#{self.SUB}")
        self.assertEqual(proc.latest_version(f"{url}#{self.SUB}", head(self.repo)), ("0.2.0", ""))
        got = proc.changes_of(f"{url}#{self.SUB}", head(self.repo), rec)
        self.assertIn("+second", got["profile"]["lines"])
        self.run_cli("update", "analyst")
        self.assertEqual(self.state_file()["installed"]["analyst"]["version"], "0.2.0")

    def test_a_missing_subfolder_installs_nothing(self):
        out = self.fails("install", f"{self.repo}#hub/specialists/nope", "--cwd", os.path.join(self.tmp, "w"))
        self.assertIn("hub/specialists/nope", out)
        self.assertEqual(self.hub.sessions, {})

    def test_a_subfolder_may_not_leave_the_repo(self):
        os.symlink(self.tmp, os.path.join(self.repo, "link"))
        commit(self.repo, "link")
        for bad in ("..", "../pkg", "hub/../..", "/etc", "link", "a\\b", "C:/x", "./."):
            out = self.fails("install", f"{self.repo}#{bad}", "--cwd", os.path.join(self.tmp, "w"))
            self.assertIn("subfolder", out, bad)
        self.assertEqual(self.hub.sessions, {})

    def test_a_remote_url_with_a_subfolder_is_a_link_of_ones_own(self):
        url = "https://gitlab.example.com/team/repo.git#hub/specialists/x"
        self.assertEqual(sp.find(url), (None, url))
        self.assertEqual(sp.find(self.addr), (None, self.addr))

    def test_adopt_takes_a_subfolder(self):
        self.hub.sessions["analyst"] = {"state": "idle", "session_id": "sid-analyst", "kind": "work", "role": "agent"}
        os.makedirs(os.path.dirname(self.hub.agent_file("analyst")))
        pathlib.Path(self.hub.agent_file("analyst")).write_text("# by hand\n", encoding="utf-8")
        self.run_cli("adopt", "analyst", self.addr)
        rec = self.state_file()["installed"]["analyst"]
        self.assertEqual((rec["repo"], rec["commit"]), (self.addr, self.first))

    def test_the_process_reads_the_version_inside_the_subfolder(self):
        self.put("0.7.0", "second\n")
        self.assertEqual(proc.latest_version(self.addr), ("0.7.0", ""))
        self.assertEqual(proc.latest_version(self.addr, self.first), ("0.1.0", ""))
        self.assertTrue(proc.latest_version(f"{self.repo}#hub/specialists/nope")[1])

    def test_the_process_diff_reads_the_profile_inside_the_subfolder(self):
        self.put("0.2.0", "second\n")
        rec = {"commit": self.first, "tool_ids": [], "plugins": []}
        got = proc.changes_of(self.addr, head(self.repo), rec)
        self.assertEqual(got["profile"]["added"], 1)
        self.assertIn("+second", got["profile"]["lines"])


class GitAccess(Base):
    """A private repo on a server that asks for a login: no windows, no hang, a clear reason."""

    def spy(self, work, fake=None):
        """env and timeout of every git run while `work` goes; `fake(cmd)` may answer instead of git."""
        calls, real = [], subprocess.run

        def run(cmd, *a, **kw):
            if isinstance(cmd, (list, tuple)) and cmd and cmd[0] == "git":
                calls.append((list(cmd), kw))
                if fake and fake(cmd) is not None:
                    return fake(cmd)
            return real(cmd, *a, **kw)
        subprocess.run = run
        try:
            work()
        finally:
            subprocess.run = real
        return calls

    def talk(self, repo="https://gitlab.example.com/team/repo.git", sha="", sub=""):
        try:
            sp.fetch(repo + (f"#{sub}" if sub else ""), sha)
        except SystemExit as e:
            return str(e)

    def refuse(self, text, code=128):
        return lambda cmd: subprocess.CompletedProcess(cmd, code, "", text) if any(x in cmd for x in ("clone", "fetch")) else None

    def test_git_never_asks_and_never_hangs(self):
        calls = self.spy(lambda: self.talk(), self.refuse("fatal: nope"))
        self.assertTrue(calls)
        for cmd, kw in calls:
            self.assertEqual(kw["env"]["GIT_TERMINAL_PROMPT"], "0", cmd)
            self.assertEqual(kw["env"]["GCM_INTERACTIVE"], "never", cmd)
            self.assertTrue(kw.get("timeout"), cmd)

    def test_no_access_is_said_in_words(self):
        for text in ("fatal: could not read Username for 'https://gitlab.example.com': terminal prompts disabled",
                     "remote: HTTP Basic: Access denied\nfatal: Authentication failed for 'https://gitlab.example.com/x.git/'",
                     "fatal: unable to access 'https://gitlab.example.com/x.git/': The requested URL returned error: 403",
                     "git@gitlab.example.com: Permission denied (publickey).\nfatal: Could not read from remote repository.",
                     "remote: The project you were looking for could not be found or you don't have permission to view it.\n"
                     "fatal: repository 'https://gitlab.example.com/x.git/' not found"):
            for sha in ("", "a" * 40):
                got = []
                self.spy(lambda: got.append(self.talk(sha=sha)), self.refuse(text))
                self.assertIn("no access", got[0], text)
                self.assertIn("read access", got[0], text)

    def test_other_failures_keep_git_words(self):
        got = []
        self.spy(lambda: got.append(self.talk()), self.refuse("fatal: unable to access: Could not resolve host: gitlab.example.com"))
        self.assertIn("Could not resolve host", got[0])
        self.assertNotIn("no access", got[0])

    def test_a_silent_server_is_a_timeout_not_a_hang(self):
        def hang(cmd):
            if any(x in cmd for x in ("clone", "fetch")):
                raise subprocess.TimeoutExpired(cmd, 1)
        got = []
        self.spy(lambda: got.append(self.talk()), hang)
        self.assertIn("did not answer", got[0])
        self.assertIn("read access", got[0])     # the usual cause: a login that was never given

    def test_a_password_in_the_address_is_not_printed(self):
        got = []
        self.spy(lambda: got.append(self.talk("https://oauth2:glpat-SECRET123456@gitlab.example.com/x.git")),
                 self.refuse("fatal: Authentication failed for 'https://oauth2:glpat-SECRET123456@gitlab.example.com/x.git/'"))
        self.assertNotIn("SECRET123456", got[0])


class HubCommand(unittest.TestCase):
    """The hub command: SPECIALISTS_HUB first, then shutil.which (hub.cmd on Windows), then HUB_NESTED_*."""
    def setUp(self):
        self.old = sp.HUB, sp.shutil.which, {k: os.environ.get(k) for k in ("HUB_NESTED_PYTHON", "HUB_NESTED_HUB")}
        sp.HUB = ""
        self.addCleanup(self.unpatch)

    def unpatch(self):
        sp.HUB, sp.shutil.which = self.old[0], self.old[1]
        for k, v in self.old[2].items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)

    def test_which_path_wins_over_bare_name(self):
        cmd = r"C:\hub\nested\hub.cmd"
        sp.shutil.which = lambda name: cmd if name == "hub" else None
        self.assertEqual(sp.hub_cmd(), [cmd])

    def test_env_override_wins_over_which(self):
        sp.HUB = "/opt/my-hub"
        sp.shutil.which = lambda name: r"C:\hub.cmd"
        self.assertEqual(sp.hub_cmd(), ["/opt/my-hub"])

    def test_nested_pair_when_not_in_path(self):
        sp.shutil.which = lambda name: None
        os.environ["HUB_NESTED_PYTHON"], os.environ["HUB_NESTED_HUB"] = "C:/py/python.exe", "C:/hub/bin/hub"
        self.assertEqual(sp.hub_cmd(), ["C:/py/python.exe", "C:/hub/bin/hub"])

    def test_nested_needs_both(self):
        sp.shutil.which = lambda name: None
        os.environ["HUB_NESTED_PYTHON"] = "C:/py/python.exe"
        os.environ.pop("HUB_NESTED_HUB", None)
        self.assertEqual(sp.hub_cmd(), ["hub"])

    def test_hub_run_uses_resolved_command(self):
        seen = []
        old = sp.subprocess.run
        sp.subprocess.run = lambda cmd, **kw: seen.append(cmd) or type("R", (), {"returncode": 0, "stdout": "ok", "stderr": ""})()
        self.addCleanup(setattr, sp.subprocess, "run", old)
        cmd = r"C:\hub\nested\hub.cmd"
        sp.shutil.which = lambda name: cmd
        self.assertEqual(sp.hub_run("status", "--json"), (0, "ok"))
        self.assertEqual(seen, [[cmd, "status", "--json"]])


class Utf8Streams(unittest.TestCase):
    def test_non_utf8_streams_are_switched(self):
        raw_out, raw_err = io.BytesIO(), io.BytesIO()
        out = io.TextIOWrapper(raw_out, encoding="cp1251", write_through=True)
        err = io.TextIOWrapper(raw_err, encoding="cp866", write_through=True)
        old = sp.sys.stdout, sp.sys.stderr
        sp.sys.stdout, sp.sys.stderr = out, err
        try:
            sp.utf8_streams()
            print("Catalog \u2713")
            print("Error \u2713", file=sp.sys.stderr)
        finally:
            sp.sys.stdout, sp.sys.stderr = old
        self.assertEqual(raw_out.getvalue().decode("utf-8").replace("\r\n", "\n"), "Catalog \u2713\n")
        self.assertEqual(raw_err.getvalue().decode("utf-8").replace("\r\n", "\n"), "Error \u2713\n")

    def test_streams_without_reconfigure_are_left_alone(self):
        old = sp.sys.stdout, sp.sys.stderr
        sp.sys.stdout, sp.sys.stderr = io.StringIO(), io.StringIO()
        try:
            sp.utf8_streams()
        finally:
            sp.sys.stdout, sp.sys.stderr = old

    def test_main_switches_streams(self):
        seen = []
        old = sp.utf8_streams
        sp.utf8_streams = lambda: seen.append(1)
        self.addCleanup(setattr, sp, "utf8_streams", old)
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            sp.main([])
        self.assertEqual(seen, [1])


class PageFiles(unittest.TestCase):
    """The plugin page: the file from the manifest exists; every catalog package has what the view shows."""

    def test_web_and_catalog_rows(self):
        root = pathlib.Path(__file__).resolve().parent.parent
        man = json.loads((root / "hub-plugin.json").read_text(encoding="utf-8"))
        self.assertTrue((root / man["web"]).is_file())
        self.assertIn("sidebar.group", (root / man["web"]).read_text(encoding="utf-8"))
        for p in json.loads((root / "specialists.json").read_text(encoding="utf-8")):
            self.assertTrue(p["name"] and p["repo"] and p["version"] and p["icon"] and p["about"], p)

    def test_every_catalog_entry_pins_a_full_commit(self):
        root = pathlib.Path(__file__).resolve().parent.parent
        for p in json.loads((root / "specialists.json").read_text(encoding="utf-8")):
            self.assertRegex(p.get("commit", ""), r"^([0-9a-f]{40}|[0-9a-f]{64})$", p["name"])

    def test_nothing_names_the_slot_only_our_core_has(self):
        root = pathlib.Path(__file__).resolve().parent.parent
        man = json.loads((root / "hub-plugin.json").read_text(encoding="utf-8"))
        for text in (man["description"], man["i18n"]["ru"]["description"], man.get("why", ""),
                     (root / "README.md").read_text(encoding="utf-8")):
            self.assertNotIn("sidebar.group", text)
            self.assertNotRegex(text, r'the "\+"|"\+" ')

    def test_manifest_texts_fit_the_catalog(self):
        root = pathlib.Path(__file__).resolve().parent.parent
        man = json.loads((root / "hub-plugin.json").read_text(encoding="utf-8"))
        for text in (man["description"], man["i18n"]["ru"]["description"]):
            self.assertLessEqual(len(text), 300, text)

    def test_no_private_traces_in_the_plugin(self):
        root = pathlib.Path(__file__).resolve().parent.parent
        names = [p for p in root.rglob("*") if p.is_file() and ".git" not in p.parts and p.suffix in
                 (".md", ".json", ".py", ".js", ".mjs", "")]
        for path in names:
            if path.name in ("test_specialists.py", "specialists", "public_branch.py"):   # these hold the leak patterns themselves
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            for kind, rx in sp.LEAKS:
                self.assertIsNone(rx.search(text), f"{path}: {kind}")


MAIN = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "main.py")
mloader = importlib.machinery.SourceFileLoader("specialists_process", MAIN)
proc = importlib.util.module_from_spec(importlib.util.spec_from_loader("specialists_process", mloader))
mloader.exec_module(proc)


class Process(unittest.TestCase):
    """The plugin process: version check for the "Check for updates" button; all in a temp folder, no network."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.old = (proc.STATE, proc.CATALOG, proc.STATUS)
        proc.STATE = os.path.join(self.tmp, "state")
        proc.CATALOG = os.path.join(self.tmp, "specialists.json")
        proc.STATUS = os.path.join(self.tmp, "status.json")
        self.addCleanup(lambda: setattr(proc, "STATE", self.old[0]) or setattr(proc, "CATALOG", self.old[1])
                        or setattr(proc, "STATUS", self.old[2]))
        self.installed({"analyst": ("analyst", "0.1.0"), "writer": ("writer", "0.3.0")})

    def installed(self, agents):
        os.makedirs(os.path.join(proc.STATE, "specialists"), exist_ok=True)
        with open(os.path.join(proc.STATE, "specialists", "state.json"), "w", encoding="utf-8") as f:
            json.dump({"installed": {a: {"package": p, "version": v, "repo": "https://example.invalid/" + p, "commit": "a" * 40}
                                     for a, (p, v) in agents.items()}}, f)

    def test_newer_compares_numbers_not_strings(self):
        self.assertTrue(proc.newer("0.10.0", "0.9.0"))
        self.assertFalse(proc.newer("0.9.0", "0.10.0"))
        self.assertFalse(proc.newer("0.1.0", "0.1.0"))
        self.assertFalse(proc.newer("", "0.1.0"))
        self.assertFalse(proc.newer("0.2.0", ""))
        self.assertTrue(proc.newer("beta", "0.1.0"))   # not numbers: a different string is newer

    def test_check_marks_only_the_lagging_package(self):
        answers = {"https://example.invalid/analyst": ("0.2.0", ""), "https://example.invalid/writer": ("0.3.0", "")}
        proc.check_all(now=100, probe=lambda repo, commit="": answers[repo])
        status = proc.build("c-1")
        self.assertEqual(status["req"], "c-1")
        self.assertEqual(status["checked_at"], 100)
        self.assertEqual(status["rows"]["analyst"], {"package": "analyst", "installed": "0.1.0", "latest": "0.2.0",
                                                     "update": True, "error": ""})
        self.assertFalse(status["rows"]["writer"]["update"])

    def test_one_package_failing_does_not_hide_the_rest(self):
        def probe(repo, commit=""):
            return ("", "Could not resolve host") if repo.endswith("analyst") else ("0.4.0", "")
        proc.check_all(now=1, probe=probe)
        rows = proc.build()["rows"]
        self.assertEqual(rows["analyst"]["error"], "Could not resolve host")
        self.assertFalse(rows["analyst"]["update"])
        self.assertTrue(rows["writer"]["update"])

    def test_the_catalog_address_and_pin_win_for_a_catalog_package(self):
        with open(proc.CATALOG, "w", encoding="utf-8") as f:
            json.dump([{"name": "analyst", "repo": "https://example.invalid/moved", "commit": "1" * 40}], f)
        seen = []
        proc.check_all(now=1, probe=lambda repo, commit="": seen.append((repo, commit)) or ("0.1.0", ""))
        self.assertIn(("https://example.invalid/moved", "1" * 40), seen)   # where the catalog moved it, at its pin
        self.assertNotIn("https://example.invalid/analyst", [r for r, _ in seen])   # never the old repo's head

    def test_a_package_of_ones_own_address_is_checked_there(self):
        with open(os.path.join(proc.STATE, "specialists", "state.json"), "w", encoding="utf-8") as f:
            json.dump({"installed": {"analyst": {"package": "analyst", "version": "0.1.0", "source": "own",
                                                 "repo": "https://example.invalid/mine"}}}, f)
        with open(proc.CATALOG, "w", encoding="utf-8") as f:
            json.dump([{"name": "analyst", "repo": "https://example.invalid/moved", "commit": "1" * 40}], f)
        seen = []
        proc.check_all(now=1, probe=lambda repo, commit="": seen.append((repo, commit)) or ("0.1.0", ""))
        self.assertEqual(seen, [("https://example.invalid/mine", "")])

    def blind_catalog(self, kind):
        if kind == "empty":
            with open(proc.CATALOG, "w", encoding="utf-8") as f:
                json.dump([], f)
        else:
            self.assertFalse(os.path.exists(proc.CATALOG))   # unreadable: there is no file

    def test_an_unreadable_or_empty_catalog_is_checked_at_the_installed_commit_only(self):
        for kind in ("unreadable", "empty"):
            with self.subTest(kind):
                self.blind_catalog(kind)
                seen = []
                proc.check_all(now=1, probe=lambda repo, commit="": seen.append((repo, commit)) or ("0.1.0", ""))
                self.assertIn(("https://example.invalid/analyst", "a" * 40), seen)   # exactly where it was installed
                self.assertNotIn(("https://example.invalid/analyst", ""), seen)      # never the repo's head

    def test_an_unreadable_or_empty_catalog_without_a_recorded_commit_is_not_asked(self):
        for kind in ("unreadable", "empty"):
            with self.subTest(kind):
                with open(os.path.join(proc.STATE, "specialists", "state.json"), "w", encoding="utf-8") as f:
                    json.dump({"installed": {"analyst": {"package": "analyst", "version": "0.1.0",
                                                         "repo": "https://example.invalid/analyst"}}}, f)
                self.blind_catalog(kind)
                seen = []
                proc.check_all(now=1, probe=lambda repo, commit="": seen.append((repo, commit)) or ("0.9.0", ""))
                self.assertEqual(seen, [])   # no pin to ask at: the head is not an answer
                row = proc.build()["rows"]["analyst"]
                self.assertFalse(row["update"])
                self.assertIn("without a pin", row["error"])

    def test_installed_version_follows_state_without_a_new_check(self):
        proc.check_all(now=1, probe=lambda repo, commit="": ("0.2.0", ""))
        self.assertTrue(proc.build()["rows"]["analyst"]["update"])
        self.installed({"analyst": ("analyst", "0.2.0"), "writer": ("writer", "0.3.0")})   # specialists update ran
        self.assertFalse(proc.build()["rows"]["analyst"]["update"])

    def test_requests_are_only_the_owners_check_posts(self):
        batch = [{"id": "p1", "text": "check c-1", "by": "owner"}, {"id": "p2", "text": "check c-2", "by": "agent"},
                 {"id": "p3", "text": "hello", "by": "owner"}, {"id": "p4", "text": "check c-3 and more", "by": "owner"}]
        self.assertEqual(proc.requests(batch), ["c-1"])   # another author and extra text do not count
        self.assertEqual(proc.seq({"id": "p42"}), 42)
        self.assertEqual(proc.seq({"id": "x"}), 0)

    def test_publish_writes_only_on_change(self):
        proc.publish("a")
        first = os.stat(proc.STATUS).st_mtime_ns
        proc.publish("a")
        self.assertEqual(os.stat(proc.STATUS).st_mtime_ns, first)
        proc.publish("b")
        with open(proc.STATUS, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["req"], "b")

    def test_latest_version_from_a_git_repo_and_a_plain_folder(self):
        repo = package(os.path.join(self.tmp, "repo"), man=dict(MAN, version="0.5.0"))
        commit(repo)
        self.assertEqual(proc.latest_version(repo), ("0.5.0", ""))
        plain = package(os.path.join(self.tmp, "plain"), man=dict(MAN, version="0.6.1"))
        self.assertEqual(proc.latest_version(plain), ("0.6.1", ""))
        empty = os.path.join(self.tmp, "empty")
        os.makedirs(empty)
        self.assertEqual(proc.latest_version(empty)[0], "")
        version, why = proc.latest_version(os.path.join(self.tmp, "nowhere"))
        self.assertEqual(version, "")
        self.assertTrue(why)


class ProcessPinned(Process):
    """The update check follows the catalog's pin and shows what an update would change in the profile."""

    def setUp(self):
        super().setUp()
        self.repo = package(os.path.join(self.tmp, "repo"), claude=CLAUDE + "one\nkeep\n")
        commit(self.repo, "one")
        self.one = head(self.repo)
        package(self.repo, man=dict(MAN, version="0.2.0"), claude=CLAUDE + "two\nkeep\n")
        commit(self.repo, "two")
        self.two = head(self.repo)
        package(self.repo, man=dict(MAN, version="0.3.0"), claude=CLAUDE + "three\nkeep\n")
        commit(self.repo, "three")

    def pin(self, sha):
        with open(proc.CATALOG, "w", encoding="utf-8") as f:
            json.dump([{"name": "analyst", "repo": self.repo, "version": "0.1.0", "commit": sha}], f)

    def record(self, **extra):
        os.makedirs(os.path.join(proc.STATE, "specialists"), exist_ok=True)
        with open(os.path.join(proc.STATE, "specialists", "state.json"), "w", encoding="utf-8") as f:
            json.dump({"installed": {"analyst": dict({"package": "analyst", "version": "0.1.0", "repo": self.repo}, **extra)}}, f)

    def test_latest_version_is_read_at_the_pin_not_at_the_head(self):
        self.assertEqual(proc.latest_version(self.repo, self.two), ("0.2.0", ""))
        self.assertEqual(proc.latest_version(self.repo), ("0.3.0", ""))
        version, why = proc.latest_version(self.repo, "f" * 40)
        self.assertEqual(version, "")
        self.assertTrue(why)

    def test_a_pinned_package_must_be_a_git_repo(self):
        plain = package(os.path.join(self.tmp, "plain"), man=dict(MAN, version="0.6.1"))
        self.assertEqual(proc.latest_version(plain, self.one)[0], "")

    def test_the_check_asks_at_the_pin(self):
        self.pin(self.two)
        self.record(commit=self.one)
        proc.check_all(now=1)
        row = proc.build()["rows"]["analyst"]
        self.assertEqual(row["latest"], "0.2.0")
        self.assertTrue(row["update"])

    def test_same_version_other_commit_is_still_an_update_with_its_preview(self):
        package(self.repo, man=dict(MAN, version="0.1.0"), claude=CLAUDE + "other\nkeep\n",
                extra={"plugins/x/.claude-plugin/plugin.json": "{}"})
        commit(self.repo, "same version")
        pin = head(self.repo)
        self.pin(pin)
        self.record(commit=self.one)
        proc.check_all(now=1)
        row = proc.build()["rows"]["analyst"]
        self.assertTrue(row["update"])
        ch = row["changes"]
        self.assertEqual((ch["base"], ch["to"]), (self.one, pin))
        self.assertTrue(ch["profile"]["known"])
        self.assertIn("+other", ch["profile"]["lines"])
        self.assertIn("-one", ch["profile"]["lines"])
        self.assertNotIn("+keep", ch["profile"]["lines"])

    def test_changes_name_tools_and_plugins(self):
        self.pin(self.two)
        man = dict(MAN, version="0.2.0", agent=dict(MAN["agent"], tools={"need": [{"id": "figma", "why": "x"}], "optional": []}))
        package(self.repo, man=man, claude=CLAUDE)
        commit(self.repo, "tools")
        pin = head(self.repo)
        ch = proc.changes_of(self.repo, pin, {"package": "analyst", "version": "0.1.0", "commit": self.one,
                                              "tool_ids": ["research"], "plugins": []})
        self.assertEqual(ch["tools"]["added"], ["figma"])
        self.assertEqual(ch["tools"]["removed"], ["research"])

    def test_a_package_the_catalog_dropped_is_not_asked_and_is_marked(self):
        self.pin(self.two)
        self.record(commit=self.one)
        with open(proc.CATALOG, "w", encoding="utf-8") as f:    # readable, but analyst is gone from it
            json.dump([{"name": "writer", "repo": self.repo, "version": "0.1.0", "commit": self.two}], f)
        asked = []
        proc.check_all(now=1, probe=lambda repo, commit="": asked.append(repo) or ("9.9.9", ""))
        self.assertEqual(asked, [])
        row = proc.build()["rows"]["analyst"]
        self.assertTrue(row["dropped"])
        self.assertFalse(row["update"])
        self.assertEqual((row["latest"], row["error"]), ("", ""))
        self.assertNotIn("changes", row)

    def test_an_own_package_is_still_asked_when_the_catalog_drops_the_name(self):
        self.record(source="own", commit=self.one)
        with open(proc.CATALOG, "w", encoding="utf-8") as f:
            json.dump([{"name": "writer", "repo": self.repo, "version": "0.1.0", "commit": self.two}], f)
        proc.check_all(now=1)
        row = proc.build()["rows"]["analyst"]
        self.assertFalse(row.get("dropped"))
        self.assertEqual(row["latest"], "0.3.0")

    def test_a_record_without_a_commit_has_no_moved_flag_and_no_diff(self):
        self.pin(self.two)
        self.record()    # installed by 0.9.0: no commit recorded
        proc.check_all(now=1)
        row = proc.build()["rows"]["analyst"]
        self.assertTrue(row["update"])           # 0.1.0 < 0.2.0 by version
        self.assertNotIn("changes", row)

    def test_a_preview_for_another_base_is_not_shown(self):
        self.pin(self.two)
        self.record(commit=self.one)
        proc.check_all(now=1)
        self.record(commit=self.two)              # updated meanwhile: the old preview is stale
        self.assertNotIn("changes", proc.build()["rows"]["analyst"])

    def test_git_gets_the_address_after_two_dashes(self):
        marker = os.path.join(self.tmp, "ran")
        evil = f"--upload-pack=touch {marker}"
        self.assertEqual(proc.latest_version(evil)[0], "")
        self.assertEqual(proc.latest_version(evil, self.one)[0], "")
        self.assertIsNone(proc.changes_of(evil, self.one, {"commit": self.two}))
        self.assertFalse(os.path.exists(marker))


if __name__ == "__main__":
    unittest.main()
