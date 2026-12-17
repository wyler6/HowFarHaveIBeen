"""Offline tests for HowFarHaveIBeen: runs the addon under Lua 5.1 (lupa) with a mocked WoW API.

Usage:  python tests/run_tests.py
Requires: pip install lupa
"""
import os
import sys
import traceback

try:
    from lupa import lua51 as lupa_rt
    RUNTIME = "lupa.lua51"
except ImportError:  # pragma: no cover
    try:
        from lupa import luajit21 as lupa_rt
        RUNTIME = "lupa.luajit21"
    except ImportError:
        import lupa as lupa_rt
        RUNTIME = "lupa (default runtime)"

HERE = os.path.dirname(os.path.abspath(__file__))
ADDON_DIR = os.path.dirname(HERE)  # the repo root IS the addon folder
ADDON = "HowFarHaveIBeen"
TOC_PATH = os.path.join(ADDON_DIR, ADDON + ".toc")


def read_toc_lua_files(path=TOC_PATH):
    """Every non-comment .toc line ending in .lua, in load order."""
    files = []
    with open(path, encoding="utf-8-sig") as fh:
        for line in fh:
            line = line.strip()
            if line and not line.startswith("#") and line.lower().endswith(".lua"):
                files.append(line.replace("\\", "/"))
    if not files:
        raise SystemExit("No .lua files listed in %s" % path)
    return files


LUA_FILES = read_toc_lua_files()
DT = 0.05


def lpath(p):
    return p.replace("\\", "/")


class Env:
    """A fresh Lua state with the mock loaded and the addon started."""

    def __init__(self, db=None, start=True, setup=None):
        self.L = lupa_rt.LuaRuntime(unpack_returned_tuples=True)
        L = self.L
        self.G = L.globals()
        L.execute('dofile("%s")' % lpath(os.path.join(HERE, "wow_mock.lua")))
        self.MOCK = self.G.MOCK
        self.globals_before = set(self.G.keys())
        if setup:
            setup(self)
        if db is not None:
            self.G.HowFarHaveIBeenDB = self._adopt(db)
        self.ns = L.table()
        loader = L.eval("function(path, name, ns) local f = assert(loadfile(path)); f(name, ns) end")
        for fname in LUA_FILES:
            loader(lpath(os.path.join(ADDON_DIR, *fname.split("/"))), ADDON, self.ns)
        if start:
            self.fire("ADDON_LOADED", ADDON)
            self.fire("PLAYER_LOGIN")
            self.fire("PLAYER_ENTERING_WORLD")

    # -- helpers ---------------------------------------------------------
    def _adopt(self, v):
        """Deep-copy a Lua table from another runtime (a saved-variables reload)."""
        if lupa_rt.lua_type(v) == "table":
            t = self.L.table()
            for k in v.keys():
                t[k] = self._adopt(v[k])
            return t
        return v

    def tbl(self, **kw):
        return self.L.table_from(kw)

    def fire(self, event, *args):
        self.G.FireEvent(event, *args)

    def step(self, dt=DT):
        self.MOCK.time = self.MOCK.time + dt
        self.G.TickFrames(dt)

    def set_pos(self, x, y=0.0, inst=1):
        self.MOCK.unitPos = self.tbl(x=x, y=y, instanceID=inst)

    def set_map_pos(self, px, py=0.5):
        self.MOCK.mapPos = self.tbl(x=px, y=py)

    def run_line(self, seconds, speed, mode="unit", inst=1, x0=None):
        """Move along +x at `speed` yd/s for `seconds`, stepping 0.05 s."""
        self.MOCK.speed = speed
        n = int(round(seconds / DT))
        if mode == "unit":
            x = self.x_unit if x0 is None else x0
            for _ in range(n):
                x += speed * DT
                self.set_pos(x, 0.0, inst)
                self.step()
            self.x_unit = x
        elif mode == "map":
            w = self.MOCK.mapWorldSize[1]
            x = self.x_map if x0 is None else x0
            for _ in range(n):
                x += speed * DT
                self.set_map_pos(x / w)
                self.step()
            self.x_map = x
        else:  # "none": no position data at all
            for _ in range(n):
                self.step()

    x_unit = 100.0
    x_map = 400.0

    def totals(self):
        c = self.ns.char
        return {k: c[k] for k in ("walk", "run", "swim", "glide", "mount", "ghost")}

    def session(self):
        s = self.ns.GetSessionTotals()
        return {k: s[k] for k in ("walk", "run", "swim", "glide", "mount", "ghost")}

    def slash(self, text):
        self.G.SlashCmdList["HOWFAR"](text)

    def chat(self):
        return [v for _, v in sorted(self.MOCK.chat.items())]

    def texts(self):
        return [fs._text for _, fs in sorted(self.MOCK.fontStrings.items())]

    def tooltip(self):
        return [v for _, v in sorted(self.MOCK.tooltip.items())]


def approx(actual, expected, tol, label=""):
    assert abs(actual - expected) <= tol, "%s expected %s +/- %s, got %s" % (label, expected, tol, actual)


def only(env, cat, expected, tol):
    t = env.totals()
    approx(t[cat], expected, tol, cat)
    for k, v in t.items():
        if k != cat:
            assert v == 0, "%s should be 0, got %s" % (k, v)


# ---------------------------------------------------------------- tests
def t_a_run_unitposition():
    e = Env()
    e.run_line(10, 7)
    only(e, "run", 70, 1)


def t_b_walk():
    e = Env()
    e.run_line(10, 2.5)
    only(e, "walk", 25, 1)


def t_b2_stop_after_run_is_not_walk():
    # Regression (seen in real saved data): the sample taken just after the
    # player stops has speed 0, but the distance it credits was covered at run
    # speed, so it must count as "run", not "walk".
    e = Env()
    for _ in range(10):
        e.run_line(1.1, 7)   # 1.1 s ends between samples, leaving distance in flight
        e.MOCK.speed = 0
        for _ in range(20):  # stand still for 1 s
            e.step()
    only(e, "run", 77, 1)


def t_c_cmap_path():
    e = Env(setup=lambda e: setattr(e.MOCK, "unitPositionExists", False))
    e.MOCK.mapWorldSize = e.L.table_from({1: 4000, 2: 2600})
    e.run_line(10, 7, mode="map")
    only(e, "run", 70, 1)
    assert e.ns.lastMethod == "position"


def t_d_speed_integration():
    e = Env()
    e.run_line(10, 7, mode="none")
    only(e, "run", 70, 2)
    assert e.ns.lastMethod == "speed"


def t_e_secret_speed():
    e = Env()
    e.MOCK.secretSpeed = True
    e.run_line(10, 7)  # position available
    approx(e.totals()["run"], 70, 3, "run w/ secret speed + position")
    e2 = Env()
    e2.MOCK.secretSpeed = True
    e2.run_line(10, 7, mode="none")
    assert sum(e2.totals().values()) == 0
    assert e2.ns.lastMethod == "none"
    e2.slash("debug")  # debug must also cope with secret speed


def t_f_categories():
    e = Env()
    e.MOCK.mounted = True
    e.run_line(10, 14)
    only(e, "mount", 140, 3)
    e = Env()
    e.MOCK.swimming = True
    e.run_line(10, 4.7)
    only(e, "swim", 47, 2)
    e = Env()
    e.MOCK.ghost = True
    e.MOCK.dead = True  # a ghost is flagged dead too; must still be tracked
    e.run_line(10, 7)
    only(e, "ghost", 70, 2)


def t_g_taxi():
    e = Env()
    e.MOCK.taxi = True
    e.run_line(10, 30)
    assert sum(e.totals().values()) == 0
    assert sum(e.session().values()) == 0


def panel_lines(e):
    """(top line, session line) of the panel, colour codes stripped."""
    ts = [t.replace("|cffaaaaaa", "").replace("|r", "") for t in e.texts()]
    top = [t for t in ts if t.split(":")[0] in ("On foot", "Riding", "Swimming", "Gliding", "As a ghost")]
    sess = [t for t in ts if t.startswith("Session: ")]
    assert len(top) == 1 and len(sess) == 1, ts
    return top[0], sess[0]


def t_mode1_on_foot_label():
    e = Env()
    e.run_line(5, 7)
    e.run_line(2, 7)
    top, sess = panel_lines(e)
    assert top.startswith("On foot: ") and not top.startswith("On foot: 0 "), top
    assert e.ns.CurrentMode() == "foot"


def t_mode2_riding_shows_mount_totals():
    e = Env()
    e.G.HowFarHaveIBeenDB.settings.units = "yards"
    e.run_line(5, 7)  # on foot first: ~35 yd
    e.MOCK.mounted = True
    e.run_line(10, 14)  # ~140 yd
    e.run_line(2, 14)
    top, sess = panel_lines(e)
    assert top.startswith("Riding: "), top
    mount = e.totals()["mount"]
    assert top == "Riding: " + str(e.ns.Format(mount)), (top, mount)
    assert sess == "Session: " + str(e.ns.Format(e.session()["mount"])), sess
    foot = e.totals()["run"] + e.totals()["walk"]
    assert str(e.ns.Format(foot)) != str(e.ns.Format(mount))


def t_mode3_swimming_and_ghost():
    e = Env()
    e.run_line(2, 7)
    e.MOCK.swimming = True
    e.run_line(4, 4.7)
    e.run_line(2, 4.7)
    top, sess = panel_lines(e)
    assert top == "Swimming: " + str(e.ns.Format(e.totals()["swim"])), top
    assert sess == "Session: " + str(e.ns.Format(e.session()["swim"])), sess
    e = Env()
    e.MOCK.ghost = True
    e.MOCK.dead = True
    e.run_line(4, 7)
    e.run_line(2, 7)
    top, sess = panel_lines(e)
    assert top == "As a ghost: " + str(e.ns.Format(e.totals()["ghost"])), top


def t_mode4_mount_and_stand_still():
    e = Env()
    e.run_line(3, 7)
    e.run_line(2, 0)
    assert panel_lines(e)[0].startswith("On foot: ")
    e.MOCK.mounted = True
    e.run_line(2, 0)
    assert panel_lines(e)[0].startswith("Riding: "), panel_lines(e)
    e.MOCK.mounted = False
    e.run_line(2, 0)
    assert panel_lines(e)[0].startswith("On foot: "), panel_lines(e)


def t_mode5_taxi_keeps_mode():
    e = Env()
    e.run_line(3, 7)
    e.run_line(2, 7)
    e.MOCK.taxi = True
    e.run_line(4, 30)
    e.run_line(2, 30)
    assert e.ns.CurrentMode() == "foot"
    assert panel_lines(e)[0].startswith("On foot: ")


def t_mode6_flips_without_waiting_for_refresh():
    # Try several phases of the 1 s panel refresh; a periodic refresh can only
    # explain the flip in one of them, so the others prove it is immediate.
    quick = 0
    for phase in range(5):
        e = Env()
        e.run_line(3, 7)
        e.run_line(0.25 * phase, 0)
        assert panel_lines(e)[0].startswith("On foot: ")
        e.MOCK.mounted = True
        for _ in range(7):  # 0.35 s, well under the refresh interval
            e.step()
        if panel_lines(e)[0].startswith("Riding: "):
            quick += 1
    assert quick == 5, quick


def t_mode7_km():
    e = Env()
    e.G.HowFarHaveIBeenDB.settings.units = "km"
    e.MOCK.mounted = True
    e.run_line(5, 14)
    e.run_line(2, 14)
    top, _ = panel_lines(e)
    assert top.startswith("Riding: ") and " km" in top, top


def t_h_jump():
    e = Env()
    e.run_line(3, 7)
    e.x_unit += 500
    e.run_line(3, 7)
    t = e.totals()["run"]
    approx(t, 42, 3, "run")
    assert t < 60


def t_i_boat():
    e = Env()
    e.MOCK.speed = 0
    x = 100.0
    for _ in range(200):
        x += 0.35  # carried along at 7 yd/s by a boat
        e.set_pos(x)
        e.step()
    assert sum(e.totals().values()) == 0


def t_j_space_change():
    e = Env()
    e.run_line(5, 7, inst=1)
    e.x_unit = 90000.0
    e.run_line(5, 7, inst=2)
    approx(e.totals()["run"], 70, 3, "run (instanceID change)")
    e = Env(setup=lambda e: setattr(e.MOCK, "unitPositionExists", False))
    e.run_line(5, 7, mode="map")
    e.MOCK.mapID = 2
    e.run_line(5, 7, mode="map", x0=3000.0)
    approx(e.totals()["run"], 70, 3, "run (mapID change)")


def t_k_time_gap():
    e = Env()
    e.run_line(5, 7)
    e.MOCK.time = e.MOCK.time + 5  # loading screen
    e.run_line(5, 7)
    approx(e.totals()["run"], 70, 4, "run")
    assert e.totals()["run"] < 80


def t_l_existing_db():
    e = Env(start=False)  # the pre-existing DB must be built inside the env's own Lua state
    e.G.HowFarHaveIBeenDB = e.L.eval(
        '{version=1, settings={units="km"}, chars={["Old-Realm"]={walk=100,run=200,swim=1,mount=2,ghost=3,firstSeen=5}}}')
    e.fire("ADDON_LOADED", "SomeOtherAddon")
    e.fire("ADDON_LOADED", ADDON)
    db = e.G.HowFarHaveIBeenDB
    assert db.settings.units == "km"
    assert db.settings.locked is False and db.settings.hidden is False
    assert db.chars["Old-Realm"].walk == 100 and db.chars["Old-Realm"].firstSeen == 5
    e.fire("PLAYER_LOGIN")
    assert e.ns.charKey == "Tester", e.ns.charKey  # keys carry no realm
    assert db.chars["Tester"].run == 0
    approx(e.ns.OnFoot(e.ns.GetAccountTotals()), 300, 0.001, "account on foot")


def t_m_format():
    e = Env()
    f = e.ns.Format
    assert f(1760, "miles") == "1.00 mi", f(1760, "miles")
    assert f(1000 / 0.9144, "km") == "1.00 km", f(1000 / 0.9144, "km")
    assert "1,234,567" in f(1234567, "yards"), f(1234567, "yards")
    assert f(1234567, "yards").endswith(" yd")


def t_n_slash():
    e = Env()
    e.run_line(5, 7)
    e.slash("units km")
    assert e.G.HowFarHaveIBeenDB.settings.units == "km"
    e.slash("units furlongs")
    assert e.G.HowFarHaveIBeenDB.settings.units == "km"
    assert any("Usage" in m for m in e.chat())
    before = e.totals()["run"]
    assert before > 0
    e.slash("reset")
    assert e.totals()["run"] == before
    assert any("reset confirm" in m for m in e.chat())
    e.slash("reset confirm")
    assert sum(e.totals().values()) == 0
    n = len(e.chat())
    e.slash("debug")
    assert len(e.chat()) > n + 3
    n = len(e.chat())
    e.slash("")
    summary = " ".join(e.chat()[n:])
    assert "on foot" in summary and "session" in summary and "All characters" in summary
    e.slash("hide")
    assert e.G.HowFarHaveIBeenDB.settings.hidden is True
    e.slash("toggle")
    assert e.G.HowFarHaveIBeenDB.settings.hidden is False
    e.slash("lock")
    assert e.G.HowFarHaveIBeenDB.settings.locked is True
    e.slash("unlock")
    assert e.G.HowFarHaveIBeenDB.settings.locked is False
    e.slash("help")
    e.slash("bogus")


def t_o_chat_deferral():
    e = Env()
    e.MOCK.inCombat = True
    e.slash("units yards")
    assert len(e.chat()) == 0
    e.MOCK.inCombat = False
    e.fire("PLAYER_REGEN_ENABLED")
    assert len(e.chat()) == 1 and "yards" in e.chat()[0]
    e.fire("PLAYER_REGEN_ENABLED")
    assert len(e.chat()) == 1  # not re-sent


def t_p_ui():
    e = Env()
    panel = e.G.HowFarHaveIBeenFrame
    assert panel._shown is True
    e.run_line(3, 7)
    e.run_line(2, 7)  # more than a refresh interval passes
    e.G.HowFarHaveIBeenDB.settings.units = "yards"
    e.run_line(2, 7)
    texts = e.texts()
    assert any(t.startswith("On foot: ") and " yd" in t and not t.startswith("On foot: 0 ") for t in texts), texts
    assert any("Session: " in t for t in texts)
    # right-click opens the options window (it no longer cycles units)
    s = e.G.HowFarHaveIBeenDB.settings
    s.units = "miles"
    panel._scripts.OnMouseUp(panel, "LeftButton")
    assert e.G.HowFarHaveIBeenOptions is None
    panel._scripts.OnMouseUp(panel, "RightButton")
    assert e.G.HowFarHaveIBeenOptions._shown is True
    assert s.units == "miles"
    # tooltip
    panel._scripts.OnEnter(panel)
    tip = "\n".join(e.tooltip())
    for needle in ("How Far Have I Been", "Walked", "Ran", "Swam", "Rode", "As a ghost", "Total (this character)",
                   "This session", "All characters (on foot)", "Tracking since", "Method: Position",
                   "Drag to move", "Right-click: options"):
        assert needle in tip, "missing %r in tooltip:\n%s" % (needle, tip)
    panel._scripts.OnLeave(panel)
    # drag saves position
    panel._point = e.L.eval('{"CENTER", nil, "CENTER", 12, 34}')
    panel._scripts.OnDragStop(panel)
    assert s.point[1] == "CENTER" and s.point[4] == 34


def t_p2_ui_hidden_setting():
    e = Env(start=False)
    e.G.HowFarHaveIBeenDB = e.L.eval('{settings={hidden=true}}')
    e.fire("ADDON_LOADED", ADDON)
    e.fire("PLAYER_LOGIN")
    assert e.G.HowFarHaveIBeenFrame._shown is False


def t_q_no_leaked_globals():
    e = Env()
    e.run_line(1, 7)
    e.slash("options")  # builds the window and registers the popup
    new = set(e.G.keys()) - e.globals_before
    allowed = {"HowFarHaveIBeenDB", "HowFarHaveIBeenFrame", "HowFarHaveIBeenOptions",
               "SLASH_HOWFAR1", "SLASH_HOWFAR2"}
    assert new <= allowed, "leaked globals: %s" % sorted(new - allowed)


def t_r_standing_still_and_robust():
    e = Env()
    e.MOCK.speed = 0
    e.set_pos(10, 10)
    for _ in range(100):
        e.step()
    assert sum(e.totals().values()) == 0
    # no C_Map, no UnitPosition, no speed API at all: must not error
    e = Env()
    e.G.C_Map = None
    e.G.UnitPosition = None
    e.MOCK.unitPositionExists = False
    e.G.GetUnitSpeed = None
    for _ in range(50):
        e.step()
    e.slash("debug")


def t_s_current_source_standing_still():
    e = Env()
    e.MOCK.speed = 0
    e.set_pos(10, 10)
    assert e.ns.CurrentSource() == "UnitPosition"
    e.slash("debug")
    assert any("Position source right now: UnitPosition" in m for m in e.chat()), e.chat()
    assert any("This session:" in m and "by position" in m and "by speed estimate" in m for m in e.chat())


def t_s2_current_source_map_and_none():
    e = Env(setup=lambda e: setattr(e.MOCK, "unitPositionExists", False))
    e.set_map_pos(0.1, 0.5)
    assert e.ns.CurrentSource() == "map"
    e.slash("debug")
    assert any("Position source right now: map coordinates" in m for m in e.chat())
    e = Env(setup=lambda e: setattr(e.MOCK, "unitPositionExists", False))
    assert e.ns.CurrentSource() is None
    e.slash("debug")
    assert any("Position source right now: none" in m for m in e.chat()), e.chat()


def t_s3_current_source_before_login():
    e = Env(start=False)
    e.G.Sync()
    assert e.ns.CurrentSource() is None  # no position set yet


def t_t_method_yards():
    e = Env()
    e.run_line(10, 7)
    my = e.ns.methodYards
    total = sum(e.session().values())
    assert my.position >= 0.95 * total, (my.position, total)
    assert 0 < my.speed < 0.05 * total, (my.speed, total)
    e = Env()
    e.run_line(10, 7, mode="none")
    my = e.ns.methodYards
    total = sum(e.session().values())
    approx(my.speed, total, 0.01, "speed yards")
    assert total > 60 and my.position == 0


def t_u_tooltip_method_line():
    e = Env()
    panel = e.G.HowFarHaveIBeenFrame
    e.run_line(2, 7)
    panel._scripts.OnEnter(panel)
    assert "Method: Position (UnitPosition)" in e.tooltip(), e.tooltip()
    e = Env(setup=lambda e: setattr(e.MOCK, "unitPositionExists", False))
    e.set_map_pos(0.1, 0.5)
    e.G.HowFarHaveIBeenFrame._scripts.OnEnter(e.G.HowFarHaveIBeenFrame)
    assert "Method: Position (map)" in e.tooltip(), e.tooltip()
    e = Env()
    e.run_line(2, 7, mode="none")
    e.MOCK.unitPos = None
    e.G.HowFarHaveIBeenFrame._scripts.OnEnter(e.G.HowFarHaveIBeenFrame)
    assert "Method: Speed estimate" in e.tooltip(), e.tooltip()


# ---------------------------------------------------------------- milestones
FIVE_MI = 5 * 1760


def ms_env(preload=FIVE_MI - 10, cmds=()):
    e = Env()
    for c in cmds:
        e.slash(c)
    e.ns.char["run"] = preload
    return e


def sent(e):
    return [(e.MOCK.sent[i].msg, e.MOCK.sent[i].chatType) for i in range(1, len(e.MOCK.sent) + 1)]


def sounds(e):
    return [(e.MOCK.sounds[i].id, e.MOCK.sounds[i].channel) for i in range(1, len(e.MOCK.sounds) + 1)]


def t_ms1_cross_guild_sound_chat():
    e = ms_env()
    e.run_line(3, 7)
    s = sent(e)
    assert len(s) == 1, s
    msg, kind = s[0]
    assert kind == "GUILD" and "5 miles" in msg and "Tester" in msg and "-Forever" not in msg, s
    assert msg == "Tester has travelled 5 miles on foot!", msg
    assert "|" not in msg and len(msg) < 255
    assert sounds(e) == [(888, "Master")], sounds(e)
    assert any("Milestone!" in m and "5 miles" in m for m in e.chat()), e.chat()
    # ms2: keep going, still under 10 miles
    e.run_line(10, 7)
    assert len(sent(e)) == 1 and len(sounds(e)) == 1


def t_ms3_not_in_guild():
    e = ms_env()
    e.MOCK.inGuild = False
    e.run_line(3, 7)
    assert sent(e) == [] and len(sounds(e)) == 1


def t_ms4_announce_and_sound_off():
    e = ms_env(cmds=["announce off"])
    assert any("off" in m for m in e.chat())
    e.run_line(3, 7)
    assert sent(e) == [] and len(sounds(e)) == 1
    e = ms_env(cmds=["sound off"])
    e.run_line(3, 7)
    assert len(sent(e)) == 1 and sounds(e) == []
    e.slash("sound on")
    e.slash("announce on")
    s = e.G.HowFarHaveIBeenDB.settings
    assert s.milestoneSound is True and s.announceGuild is True


def t_ms5_combat_deferral():
    e = ms_env()
    e.MOCK.inCombat = True
    e.run_line(3, 7)
    assert len(sounds(e)) == 1 and sent(e) == []
    assert not any("Milestone!" in m for m in e.chat())  # local line queued too
    e.MOCK.inCombat = False
    e.fire("PLAYER_REGEN_ENABLED")
    settle(e)
    assert len(sent(e)) == 1 and "5 miles" in sent(e)[0][0]
    assert any("Milestone!" in m for m in e.chat())
    e.fire("PLAYER_REGEN_ENABLED")
    settle(e)
    assert len(sent(e)) == 1


def t_ms6_chat_lockdown_retry():
    e = ms_env()
    e.MOCK.chatLockdown = True
    e.run_line(3, 7)
    assert sent(e) == [] and len(sounds(e)) == 1
    e.MOCK.speed = 0
    for _ in range(40):  # 2 s, still locked
        e.step()
    assert sent(e) == []
    e.MOCK.chatLockdown = False
    for _ in range(110):  # 5.5 s
        e.step()
    assert len(sent(e)) == 1, sent(e)
    for _ in range(120):
        e.step()
    assert len(sent(e)) == 1


def t_ms7_km():
    e = ms_env(preload=10 * 1000 / 0.9144 - 10, cmds=["milestone 10 km"])
    assert any("Milestones every 10 km" in m for m in e.chat()), e.chat()
    e.run_line(3, 7)
    s = sent(e)
    assert len(s) == 1 and "10 km" in s[0][0], s


def t_ms8_off():
    e = ms_env(cmds=["milestone off"])
    e.run_line(3, 7)
    assert sent(e) == [] and sounds(e) == []
    assert not any("Milestone!" in m for m in e.chat())
    st = e.G.HowFarHaveIBeenDB.settings
    assert st.milestonesOn is False and st.milestoneStep == 5  # step is kept while off


def t_ms9_swim_mount_ghost_no_milestone():
    e = ms_env()
    e.MOCK.swimming = True
    e.run_line(10, 4.7)
    assert sent(e) == [] and sounds(e) == []
    e = ms_env()
    e.MOCK.mounted = True
    e.run_line(10, 14)
    assert sent(e) == [] and sounds(e) == []


def t_ms10_test_command():
    e = Env()
    e.slash("milestone test")
    assert len(sounds(e)) == 1 and sent(e) == []
    assert any("Milestone!" in m for m in e.chat())
    assert any("guild" in m.lower() and "skipped" in m for m in e.chat())


def t_ms11_defaults_merge():
    e = Env(start=False)
    e.G.HowFarHaveIBeenDB = e.L.eval(
        '{version=1, settings={units="km", locked=true}, chars={["Tester-Forever"]={walk=0,run=99999,swim=0,mount=0,ghost=0,firstSeen=5}}}')
    e.fire("ADDON_LOADED", ADDON)
    e.fire("PLAYER_LOGIN")
    s = e.G.HowFarHaveIBeenDB.settings
    assert s.milestoneStep == 5 and s.milestoneUnit == "miles"
    assert s.announceGuild is True and s.milestoneSound is True
    assert s.units == "km" and s.locked is True
    assert sent(e) == [] and sounds(e) == []  # loading never triggers a milestone


def t_ms12_singular():
    e = ms_env(preload=1760 - 10, cmds=["milestone 1 miles"])
    e.run_line(3, 7)
    s = sent(e)
    assert len(s) == 1 and "1 mile on" in s[0][0] and "1 miles" not in s[0][0], s
    assert any("Milestones every 1 mile." in m for m in e.chat()), e.chat()


def t_ms13_summary_and_slash_validation():
    e = Env()
    e.slash("")
    assert any("Next milestone: 5 miles (5.00 to go)" in m for m in e.chat()), e.chat()
    e.slash("milestone 3")  # default display unit is miles
    s = e.G.HowFarHaveIBeenDB.settings
    assert s.milestoneStep == 3 and s.milestoneUnit == "miles"
    e.slash("units km")
    e.slash("milestone 2")
    assert s.milestoneStep == 2 and s.milestoneUnit == "km"
    e.slash("units yards")
    e.slash("milestone 4")
    assert s.milestoneUnit == "miles"
    for bad in ("milestone", "milestone -1", "milestone 0", "milestone abc", "milestone 5 furlongs"):
        n = len(e.chat())
        e.slash(bad)
        assert any("Usage" in m for m in e.chat()[n:]), bad
    assert s.milestoneStep == 4
    e.slash("announce maybe")
    e.slash("milestone off")
    n = len(e.chat())
    e.slash("")
    assert any("Milestones: off" in m for m in e.chat()[n:])
    e.slash("help")
    assert any("milestone" in m for m in e.chat())


# ---------------------------------------------------------------- options window
RESET_POPUP = "HOWFARHAVEIBEEN_RESET"


def widgets(e):
    return e.ns.Options.widgets


def click(w):
    w.Click(w)


def is_checked(w):
    return bool(w.GetChecked(w))


def is_enabled(w):
    return bool(w.IsEnabled(w))


def settings_of(e):
    return e.G.HowFarHaveIBeenDB.settings


def special_frames(e):
    return [v for _, v in e.G.UISpecialFrames.items()]


def opened(preload=None, cmds=()):
    e = Env()
    for c in cmds:
        e.slash(c)
    if preload is not None:
        e.ns.char["run"] = preload
    e.slash("options")
    return e


def t_opt01_slash_toggle_and_special_frames():
    e = Env()
    assert e.G.HowFarHaveIBeenOptions is None  # built lazily
    e.slash("options")
    win = e.G.HowFarHaveIBeenOptions
    assert win is not None and win._shown is True
    assert e.G.rawequal(e.ns.Options.frame, win)
    assert "HowFarHaveIBeenOptions" in special_frames(e)
    e.slash("options")
    assert win._shown is False
    e.slash("config")
    assert win._shown is True
    e.slash("config")
    assert win._shown is False
    assert special_frames(e).count("HowFarHaveIBeenOptions") == 1
    e.slash("help")
    assert any("options" in m and "config" in m for m in e.chat())


def t_opt02_widgets_reflect_settings_on_show():
    e = Env()
    e.slash("units km")
    e.slash("milestone 2 km")
    e.slash("options")
    w = widgets(e)
    assert is_checked(w.unitKm) and not is_checked(w.unitMiles) and not is_checked(w.unitYards)
    assert is_checked(w.stepKm) and not is_checked(w.stepMiles)
    assert w.step.GetText(w.step) == "2"
    assert is_checked(w.milestonesOn) and is_checked(w.showPanel) and not is_checked(w.lockPanel)
    # Slash changes made while hidden show up on the next open.
    e.slash("options")
    e.slash("units yards")
    e.slash("lock")
    e.slash("hide")
    e.slash("milestone off")
    e.slash("announce off")
    e.slash("sound off")
    e.slash("options")
    assert is_checked(w.unitYards) and not is_checked(w.unitKm)
    assert is_checked(w.lockPanel) and not is_checked(w.showPanel)
    assert not is_checked(w.milestonesOn) and not is_checked(w.announceGuild) and not is_checked(w.sound)
    assert w.step.GetText(w.step) == "2"
    assert "Milestones: off" in w.nextText.GetText(w.nextText)


def t_opt03_show_and_lock_checkboxes():
    e = opened()
    w = widgets(e)
    panel = e.G.HowFarHaveIBeenFrame
    s = settings_of(e)
    click(w.showPanel)
    assert s.hidden is True and panel._shown is False
    click(w.showPanel)
    assert s.hidden is False and panel._shown is True
    click(w.lockPanel)
    assert s.locked is True
    click(w.lockPanel)
    assert s.locked is False


def t_opt04_units_radios():
    e = opened()
    w = widgets(e)
    s = settings_of(e)
    e.run_line(3, 7)
    click(w.unitKm)
    assert s.units == "km"
    assert is_checked(w.unitKm) and not is_checked(w.unitMiles) and not is_checked(w.unitYards)
    assert any(t.startswith("On foot") and "km" in t for t in e.texts()), e.texts()
    click(w.unitYards)
    assert s.units == "yards" and is_checked(w.unitYards) and not is_checked(w.unitKm)
    click(w.unitYards)  # clicking the selected radio keeps it selected
    assert s.units == "yards" and is_checked(w.unitYards)
    click(w.unitMiles)
    assert s.units == "miles" and is_checked(w.unitMiles) and not is_checked(w.unitYards)


SUB_CONTROLS = ("step", "stepMiles", "stepKm", "announceGuild", "sound", "test")


def t_opt05_milestones_toggle():
    e = opened(preload=FIVE_MI - 10)
    w = widgets(e)
    s = settings_of(e)
    click(w.milestonesOn)
    assert s.milestonesOn is False
    for name in SUB_CONTROLS:
        assert not is_enabled(w[name]), name
    assert is_enabled(w.milestonesOn)
    assert "Milestones: off" in w.nextText.GetText(w.nextText)
    n = len(e.chat())
    e.run_line(3, 7)
    assert sounds(e) == [] and sent(e) == []
    assert not any("Milestone!" in m for m in e.chat()[n:])
    click(w.milestonesOn)
    assert s.milestonesOn is True and s.milestoneStep == 5
    assert w.step.GetText(w.step) == "5"
    for name in SUB_CONTROLS:
        assert is_enabled(w[name]), name
    assert "Next milestone: 5 miles" in w.nextText.GetText(w.nextText)
    # Now on again: a boundary crossing announces.
    e.ns.char["run"] = FIVE_MI * 2 - 10
    e.run_line(3, 7)
    assert len(sent(e)) == 1 and len(sounds(e)) == 1, (sent(e), sounds(e))


def t_opt05b_disabled_controls_ignore_clicks():
    e = opened(cmds=["milestone off"])
    w = widgets(e)
    assert not is_enabled(w.test) and not is_enabled(w.announceGuild)
    click(w.test)
    click(w.announceGuild)
    assert sounds(e) == [] and settings_of(e).announceGuild is True


def t_opt06_step_editbox():
    e = opened()
    w = widgets(e)
    box = w.step
    s = settings_of(e)
    box.SetText(box, "3")
    box._scripts.OnEnterPressed(box)
    assert s.milestoneStep == 3 and box.GetText(box) == "3"
    for bad in ("abc", "-1", "0", "", "1000000", "inf"):
        box.SetText(box, bad)
        box._scripts.OnEnterPressed(box)
        assert s.milestoneStep == 3, bad
        assert box.GetText(box) == "3", (bad, box.GetText(box))
    box.SetText(box, "7")
    box._scripts.OnEditFocusLost(box)
    assert s.milestoneStep == 7 and box.GetText(box) == "7"
    box.SetText(box, "oops")
    box._scripts.OnEditFocusLost(box)
    assert s.milestoneStep == 7 and box.GetText(box) == "7"
    box.SetText(box, "2.5")
    box._scripts.OnEnterPressed(box)
    assert s.milestoneStep == 2.5 and box.GetText(box) == "2.5"
    # a real focus cycle also applies
    box.SetText(box, "4")
    box.SetFocus(box)
    box.ClearFocus(box)
    assert s.milestoneStep == 4
    # milestone unit radios
    click(w.stepKm)
    assert s.milestoneUnit == "km" and is_checked(w.stepKm) and not is_checked(w.stepMiles)
    click(w.stepMiles)
    assert s.milestoneUnit == "miles" and is_checked(w.stepMiles) and not is_checked(w.stepKm)
    # the live text follows the step
    box.SetText(box, "6")
    box._scripts.OnEnterPressed(box)
    e.slash("options")
    e.slash("options")
    assert "Next milestone: 6 miles" in w.nextText.GetText(w.nextText)


def t_opt07_guild_and_sound_checkboxes():
    e = opened()
    w = widgets(e)
    s = settings_of(e)
    click(w.announceGuild)
    assert s.announceGuild is False
    click(w.sound)
    assert s.milestoneSound is False
    click(w.announceGuild)
    click(w.sound)
    assert s.announceGuild is True and s.milestoneSound is True


def t_opt08_test_button():
    e = opened(cmds=["sound off"])
    w = widgets(e)
    click(w.test)
    assert len(sounds(e)) == 1 and sent(e) == []  # test always sounds, never messages the guild
    assert any("Milestone!" in m for m in e.chat())


def t_opt09_reset_totals():
    e = opened()
    e.run_line(5, 7)
    w = widgets(e)
    before = e.totals()["run"]
    assert before > 0
    click(w.resetTotals)
    assert [e.MOCK.popups[i] for i in range(1, len(e.MOCK.popups) + 1)] == [RESET_POPUP]
    assert e.totals()["run"] == before  # nothing changes until confirmed
    dlg = e.G.StaticPopupDialogs[RESET_POPUP]
    assert dlg.text == "Erase all distance totals for this character?"
    assert dlg.timeout == 0 and dlg.whileDead is True and dlg.hideOnEscape is True
    assert dlg.button1 and dlg.button2
    dlg.OnAccept()
    assert sum(e.totals().values()) == 0


def t_opt10_reset_position():
    e = opened()
    w = widgets(e)
    panel = e.G.HowFarHaveIBeenFrame
    s = settings_of(e)
    panel._point = e.L.eval('{"CENTER", nil, "CENTER", 12, 34}')
    panel._scripts.OnDragStop(panel)
    assert s.point is not None
    click(w.resetPosition)
    assert s.point is None
    assert panel._point[1] == "TOP" and panel._point[5] == -120


def t_opt11_settings_registration():
    e = Env(start=False)
    assert len(e.MOCK.settingsCategories) == 0  # never at file load
    e.fire("ADDON_LOADED", ADDON)
    assert len(e.MOCK.settingsCategories) == 0
    e.fire("PLAYER_LOGIN")
    assert len(e.MOCK.settingsCategories) == 1 and len(e.MOCK.settingsRegistered) == 1
    cat = e.MOCK.settingsCategories[1]
    assert cat.name == "How Far Have I Been" and cat.GetID() == 77
    assert e.G.rawequal(e.MOCK.settingsRegistered[1], cat)
    e.fire("PLAYER_LOGIN")
    e.fire("PLAYER_ENTERING_WORLD")
    assert len(e.MOCK.settingsCategories) == 1 and len(e.MOCK.settingsRegistered) == 1
    assert any("walked, run, swum and ridden" in t for t in e.texts())
    btn = e.ns.Options.canvasButton
    assert btn.GetText(btn) == "Open options"
    assert e.G.HowFarHaveIBeenOptions is None
    btn._scripts.OnClick(btn)
    assert e.G.HowFarHaveIBeenOptions._shown is True
    assert e.G.rawequal(e.MOCK.hiddenPanels[1], e.G.SettingsPanel)
    # no Settings API: silently skipped
    e = Env(setup=lambda e: setattr(e.G, "Settings", None))
    assert len(e.MOCK.settingsCategories) == 0 and e.ns.Options.canvasButton is None
    e.slash("options")
    assert e.G.HowFarHaveIBeenOptions._shown is True


def t_opt12_migration():
    for bad in ("0", "-3", '"abc"'):
        e = Env(start=False)
        e.G.HowFarHaveIBeenDB = e.L.eval('{settings={milestoneStep=%s}}' % bad)
        e.fire("ADDON_LOADED", ADDON)
        e.fire("PLAYER_LOGIN")
        s = settings_of(e)
        assert s.milestonesOn is False and s.milestoneStep == 5, bad
    e = Env(start=False)
    e.G.HowFarHaveIBeenDB = e.L.eval('{settings={milestoneStep=10}}')
    e.fire("ADDON_LOADED", ADDON)
    e.fire("PLAYER_LOGIN")
    s = settings_of(e)
    assert s.milestonesOn is True and s.milestoneStep == 10
    e = Env()  # fresh install
    assert settings_of(e).milestonesOn is True and settings_of(e).milestoneStep == 5
    # slash: setting a step turns milestones back on
    e.slash("milestone off")
    assert settings_of(e).milestonesOn is False
    e.slash("milestone 3")
    assert settings_of(e).milestonesOn is True and settings_of(e).milestoneStep == 3


def t_opt13_right_click_opens_options():
    e = Env()
    panel = e.G.HowFarHaveIBeenFrame
    panel._scripts.OnMouseUp(panel, "RightButton")
    win = e.G.HowFarHaveIBeenOptions
    assert win._shown is True
    panel._scripts.OnMouseUp(panel, "RightButton")
    assert win._shown is False


def t_opt14_next_text_updates():
    e = opened()
    w = widgets(e)
    before = w.nextText.GetText(w.nextText)
    assert before.startswith("Next milestone: 5 miles (5.00 to go)"), before
    e.run_line(3, 7)
    after = w.nextText.GetText(w.nextText)
    assert after.startswith("Next milestone: 5 miles") and after != before, (before, after)
    # hidden: the timer does not touch it
    e.slash("options")
    e.run_line(3, 7)
    assert w.nextText.GetText(w.nextText) == after


# ---------------------------------------------------------------- full name / surname
def surname_env(surname, name="Tester", setup=None):
    def _setup(env):
        env.MOCK.surname = surname
        env.MOCK.name = name
        if setup:
            setup(env)
    e = Env(setup=_setup)
    e.MOCK.surname = surname
    e.ns.char["run"] = FIVE_MI - 10
    e.run_line(3, 7)
    return e


def t_nm1_guild_message_full_name():
    e = surname_env("Ashvale")
    s = sent(e)
    assert len(s) == 1, s
    assert s[0][0] == "Tester Ashvale has travelled 5 miles on foot!", s
    assert any("Milestone! You've travelled 5 miles on foot." in m for m in e.chat()), e.chat()


def t_nm2_no_surname():
    for sn in (None, ""):
        e = surname_env(sn)
        assert sent(e)[0][0] == "Tester has travelled 5 miles on foot!", sent(e)


def t_nm3_secret_surname():
    e = surname_env(None, setup=lambda env: setattr(env.MOCK, "surname", env.MOCK.SECRET))
    assert sent(e)[0][0].startswith("Tester has travelled 5 miles"), sent(e)


def t_nm4_no_doubled_surname():
    e = surname_env("Ashvale", name="Tester Ashvale")
    assert sent(e)[0][0] == "Tester Ashvale has travelled 5 miles on foot!", sent(e)


def t_nm5_separator_constant():
    def setup(env):
        env.L.execute('Constants = {CharacterNameSeparatorConsts = {CHARACTERNAME_SURNAME_SEPARATOR = "_"}}')
    e = surname_env("Ashvale", setup=setup)
    assert sent(e)[0][0].startswith("Tester_Ashvale has travelled"), sent(e)
    assert e.ns.charKey == "Tester_Ashvale", e.ns.charKey


def t_nm6_summary_full_name():
    e = Env(setup=lambda env: setattr(env.MOCK, "surname", "Ashvale"))
    e.slash("")
    first = [m for m in e.chat() if "on foot:" in m][0]
    assert "Tester Ashvale on foot:" in first and "Forever" not in first, first


def preload_env(chars_lua, surname):
    e = Env(start=False)
    e.MOCK.surname = surname
    e.G.HowFarHaveIBeenDB = e.L.eval('{version=1, settings={}, chars=%s}' % chars_lua)
    e.fire("ADDON_LOADED", ADDON)
    e.fire("PLAYER_LOGIN")
    return e


def t_nm7_migration():
    e = preload_env('{["Tester-Forever"]={walk=0,run=500,swim=0,mount=0,ghost=0,firstSeen=5}}', "Ashvale")
    chars = e.G.HowFarHaveIBeenDB.chars
    assert e.ns.charKey == "Tester Ashvale", e.ns.charKey
    assert chars["Tester Ashvale"].run == 500 and chars["Tester Ashvale"].firstSeen == 5
    assert chars["Tester-Forever"] is None
    assert e.ns.char.run == 500
    approx(e.ns.OnFoot(e.ns.GetAccountTotals()), 500, 0.001, "account on foot")


def t_nm8_legacy_entries_fold_into_existing():
    # Both the first-name legacy entry and a legacy full-name entry are folded together.
    e = preload_env('{["Tester-Forever"]={walk=0,run=500,swim=0,mount=0,ghost=0,firstSeen=5},'
                    '["Tester Ashvale-Forever"]={walk=0,run=77,swim=0,mount=0,ghost=0,firstSeen=9}}', "Ashvale")
    chars = e.G.HowFarHaveIBeenDB.chars
    assert chars["Tester Ashvale"].run == 577 and chars["Tester Ashvale"].firstSeen == 5
    assert chars["Tester-Forever"] is None and chars["Tester Ashvale-Forever"] is None
    assert e.ns.char.run == 577


def t_nm9_no_surname_key_is_first_name():
    e = preload_env('{["Tester-Forever"]={walk=0,run=500,swim=0,mount=0,ghost=0,firstSeen=5}}', None)
    chars = e.G.HowFarHaveIBeenDB.chars
    assert e.ns.charKey == "Tester", e.ns.charKey
    assert chars["Tester"].run == 500 and e.ns.char.run == 500
    assert chars["Tester-Forever"] is None


# ---------------------------------------------------------------- realm-free character keys (1.4.0)
SYN = ('{["Tester Ashvale-RealmA"]={walk=10,run=500,swim=1,glide=2,mount=3,ghost=4,firstSeen=20},'
       '["Tester Ashvale-Forever"]={walk=5,run=100,swim=6,glide=7,mount=8,ghost=9,firstSeen=7},'
       '["Tester-RealmA"]={walk=1,run=2,swim=3,glide=4,mount=5,ghost=6,firstSeen=30},'
       '["Other Person"]={walk=11,run=22,swim=33,glide=44,mount=55,ghost=66,firstSeen=3},'
       '["Other-RealmA"]={walk=100,run=200,swim=300,glide=400,mount=500,ghost=600,firstSeen=4}}')
CATS = ("walk", "run", "swim", "glide", "mount", "ghost")


def fold_env(chars_lua=SYN, surname="Ashvale", realm=None, name="Tester", login=True):
    e = Env(start=False)
    e.MOCK.name = name
    e.MOCK.surname = surname
    e.MOCK.realm = realm
    e.G.HowFarHaveIBeenDB = e.L.eval('{version=1, settings={}, chars=%s}' % chars_lua)
    if login:
        e.fire("ADDON_LOADED", ADDON)
        e.fire("PLAYER_LOGIN")
        e.fire("PLAYER_ENTERING_WORLD")
    return e


def char_keys(e):
    return sorted(k for k in e.G.HowFarHaveIBeenDB.chars.keys())


def account_sum(e):
    a = e.ns.GetAccountTotals()
    return {c: a[c] for c in CATS}


def t_key1_fold_full_and_first_name_legacy():
    e = fold_env()
    c = e.G.HowFarHaveIBeenDB.chars["Tester Ashvale"]
    # sum of the RealmA, Forever and first-name-only legacy entries
    expected = {"walk": 16, "run": 602, "swim": 10, "glide": 13, "mount": 16, "ghost": 19}
    for cat in CATS:
        approx(c[cat], expected[cat], 0.001, cat)
    assert c.firstSeen == 7, c.firstSeen
    assert e.ns.charKey == "Tester Ashvale"
    assert char_keys(e) == ["Other Person", "Other-RealmA", "Tester Ashvale"], char_keys(e)


def t_key2_first_name_only_legacy_folds():
    e = fold_env('{["Tester-RealmA"]={walk=1,run=2,swim=3,glide=4,mount=5,ghost=6,firstSeen=30}}')
    chars = e.G.HowFarHaveIBeenDB.chars
    c = chars["Tester Ashvale"]
    assert (c.walk, c.run, c.swim, c.glide, c.mount, c.ghost) == (1, 2, 3, 4, 5, 6)
    assert c.firstSeen == 30
    assert chars["Tester-RealmA"] is None
    assert char_keys(e) == ["Tester Ashvale"]


def t_key3_second_login_idempotent():
    e = fold_env()
    first = {k: dict(e.G.HowFarHaveIBeenDB.chars[k].items()) for k in char_keys(e)}
    e.fire("PLAYER_LOGIN")  # a second login over the already-merged data
    assert char_keys(e) == sorted(first), char_keys(e)
    for k, v in first.items():
        now = dict(e.G.HowFarHaveIBeenDB.chars[k].items())
        assert now == v, (k, now, v)


def t_key4_key_ignores_realm():
    keys = []
    for realm in (None, "", "RealmA", "Forever"):
        e = fold_env('{["Tester Ashvale"]={walk=1,run=2,swim=3,glide=4,mount=5,ghost=6,firstSeen=9}}', realm=realm)
        keys.append(e.ns.charKey)
        assert char_keys(e) == ["Tester Ashvale"], (realm, char_keys(e))
        assert e.ns.char.run == 2
    assert keys == ["Tester Ashvale"] * 4, keys
    keys = [fold_env("{}", surname=None, realm=r).ns.charKey for r in (None, "RealmA")]
    assert keys == ["Tester", "Tester"], keys


def t_key5_others_untouched_and_account_totals_unchanged():
    before = fold_env(login=False)
    chars = before.G.HowFarHaveIBeenDB.chars
    total_before = {c: 0 for c in CATS}
    for k in char_keys(before):
        for c in CATS:
            total_before[c] += chars[k][c]
    e = fold_env()
    other = e.G.HowFarHaveIBeenDB.chars["Other Person"]
    assert (other.walk, other.run, other.swim, other.glide, other.mount, other.ghost, other.firstSeen) == (11, 22, 33, 44, 55, 66, 3)
    unrelated = e.G.HowFarHaveIBeenDB.chars["Other-RealmA"]
    assert (unrelated.walk, unrelated.run, unrelated.firstSeen) == (100, 200, 4)
    after = account_sum(e)
    for c in CATS:
        approx(after[c], total_before[c], 0.001, "account " + c)


def t_key6_merge_login_fires_nothing_even_across_milestone():
    # 3 miles + 3 miles of legacy running: the merged 6 miles crosses the 5-mile boundary.
    mi = 1760
    chars = ('{["Tester Ashvale-RealmA"]={walk=0,run=%d,swim=0,mount=0,ghost=0,firstSeen=20},'
             '["Tester Ashvale-Forever"]={walk=0,run=%d,swim=0,mount=0,ghost=0,firstSeen=7}}' % (3 * mi, 3 * mi))
    e = fold_env(chars)
    assert e.G.HowFarHaveIBeenDB.chars["Tester Ashvale"].run == 6 * mi
    assert sent(e) == [] and sounds(e) == []
    assert not any("Milestone" in m for m in e.chat()), e.chat()
    e.run_line(3, 7)  # keep moving: the already-passed 5-mile mark must not fire late
    assert sent(e) == [] and sounds(e) == []


def t_key7_no_surname_and_no_name():
    # no surname: first name is the key; "<First>-<realm>" legacy entries fold into it
    e = fold_env('{["Tester-RealmA"]={walk=1,run=2,swim=0,mount=0,ghost=0,firstSeen=4},'
                 '["Tester-Forever"]={walk=3,run=4,swim=0,mount=0,ghost=0,firstSeen=2},'
                 '["Tester"]={walk=10,run=20,swim=0,mount=0,ghost=0,firstSeen=8}}', surname=None)
    assert e.ns.charKey == "Tester"
    c = e.G.HowFarHaveIBeenDB.chars["Tester"]
    assert (c.walk, c.run, c.firstSeen) == (14, 26, 2)
    assert char_keys(e) == ["Tester"], char_keys(e)
    # no readable name: key "Unknown", nothing deleted or merged
    src = ('{["Tester-RealmA"]={walk=1,run=2,swim=0,mount=0,ghost=0,firstSeen=4},'
           '["Tester Ashvale-Forever"]={walk=3,run=4,swim=0,mount=0,ghost=0,firstSeen=2}}')
    for nm in (None, ""):
        e = fold_env(src, surname=None, name=nm)
        assert e.ns.charKey == "Unknown", e.ns.charKey
        chars = e.G.HowFarHaveIBeenDB.chars
        assert chars["Tester-RealmA"].run == 2 and chars["Tester Ashvale-Forever"].run == 4
        assert char_keys(e) == ["Tester Ashvale-Forever", "Tester-RealmA", "Unknown"], char_keys(e)
        assert chars["Unknown"].run == 0


# ---------------------------------------------------------------- progressive milestones
MI = 1760


def t_pg1_schedule():
    e = Env()
    exp = [1, 2, 3, 4, 5, 10, 20, 30, 40, 50, 60, 70, 80, 90, 100, 200, 300, 400, 500, 600, 700,
           800, 900, 1000, 2000, 3000]
    v, got = 0, []
    for _ in exp:
        v = e.ns.ProgressiveNext(v)
        got.append(v)
    assert got == exp, got
    f = e.ns.ProgressiveFloor
    assert f(0.5) is None and f(0) is None
    for v, want in ((1, 1), (4.99, 4), (5, 5), (9.99, 5), (10, 10), (99.9, 90), (100, 100),
                    (150, 100), (1000, 1000)):
        assert f(v) == want, (v, f(v), want)


def t_pg2_running_fires_on_schedule():
    e = ms_env(preload=MI - 10, cmds=["milestone progressive"])
    assert any("Milestones: progressive (1-5, then 10, 20 ... 100, 200 ...) in miles." in m for m in e.chat()), e.chat()
    e.run_line(3, 7)
    assert [m for m, _ in sent(e)] == ["Tester has travelled 1 mile on foot!"], sent(e)
    for k in (2, 3, 4, 5):
        e.ns.char["run"] = k * MI - 10
        e.run_line(3, 7)
    assert [m for m, _ in sent(e)][1:] == ["Tester has travelled %d miles on foot!" % k for k in (2, 3, 4, 5)], sent(e)
    n = len(sent(e))
    e.ns.char["run"] = 5 * MI + 100
    e.run_line(10, 7)  # well past 5, nowhere near 10
    assert len(sent(e)) == n
    e.ns.char["run"] = 10 * MI - 10
    e.run_line(3, 7)
    assert sent(e)[-1][0] == "Tester has travelled 10 miles on foot!" and len(sent(e)) == n + 1, sent(e)
    e.ns.char["run"] = 20 * MI - 10
    e.run_line(3, 7)
    assert sent(e)[-1][0] == "Tester has travelled 20 miles on foot!" and len(sent(e)) == n + 2, sent(e)


def t_pg3_switching_is_not_retroactive():
    e = ms_env(preload=7.3 * MI)
    e.slash("milestone progressive")
    assert sent(e) == [] and sounds(e) == []
    text = e.ns.NextMilestoneText()
    assert text == "Next milestone: 10 miles (2.70 to go)", text
    e.run_line(3, 7)
    assert sent(e) == []


def t_pg4_km():
    km = 1000 / 0.9144
    e = ms_env(preload=3 * km - 10, cmds=["milestone progressive km"])
    assert any("in km." in m for m in e.chat()), e.chat()
    assert settings_of(e).milestoneUnit == "km"
    e.run_line(3, 7)
    assert [m for m, _ in sent(e)] == ["Tester has travelled 3 km on foot!"], sent(e)
    assert e.ns.NextMilestoneText().startswith("Next milestone: 4 km (")


def t_pg5_slash_and_repair():
    e = Env()
    s = settings_of(e)
    assert s.milestoneMode == "fixed"
    e.slash("milestone off")
    e.slash("milestone progressive")
    assert s.milestoneMode == "progressive" and s.milestonesOn is True and s.milestoneUnit == "miles"
    e.slash("milestone progressive km")
    assert s.milestoneMode == "progressive" and s.milestoneUnit == "km"
    n = len(e.chat())
    e.slash("milestone progressive furlongs")
    assert any("Usage" in m and "progressive" in m for m in e.chat()[n:])
    assert s.milestoneUnit == "km"
    e.slash("milestone 5")
    assert s.milestoneMode == "fixed" and s.milestoneStep == 5 and s.milestoneUnit == "miles"
    e.slash("help")
    assert any("progressive" in m for m in e.chat())
    for bad in ('"bogus"', "5", "nil"):
        e.G.HowFarHaveIBeenDB = e.L.eval('{settings={milestoneMode=%s}}' % bad)
        e.fire("ADDON_LOADED", ADDON)
        assert settings_of(e).milestoneMode == "fixed", bad


def t_pg6_test_posts_nothing():
    e = ms_env(preload=7.3 * MI, cmds=["milestone progressive"])
    e.slash("milestone test")
    assert sent(e) == [] and len(sounds(e)) == 1
    assert any("Milestone!" in m and "10 miles" in m for m in e.chat()), e.chat()
    e.ns.char = None
    n = len(e.chat())
    e.ns.MilestoneTest()
    assert any("1 mile" in m for m in e.chat()[n:]), e.chat()[n:]
    assert sent(e) == []


def t_pg7_options_mode():
    e = opened()
    w = widgets(e)
    s = settings_of(e)
    assert is_checked(w.modeFixed) and not is_checked(w.modeProgressive) and is_enabled(w.step)
    click(w.modeProgressive)
    assert s.milestoneMode == "progressive"
    assert is_checked(w.modeProgressive) and not is_checked(w.modeFixed)
    assert not is_enabled(w.step) and is_enabled(w.modeFixed) and is_enabled(w.stepKm)
    assert w.nextText.GetText(w.nextText).startswith("Next milestone: 1 mile")
    click(w.milestonesOn)
    assert not is_enabled(w.modeProgressive) and not is_enabled(w.step)
    click(w.milestonesOn)
    assert not is_enabled(w.step) and is_enabled(w.modeProgressive)
    click(w.modeFixed)
    assert s.milestoneMode == "fixed" and is_enabled(w.step)
    assert w.nextText.GetText(w.nextText).startswith("Next milestone: 5 miles")
    e.slash("milestone progressive")
    e.slash("options")
    e.slash("options")
    assert is_checked(w.modeProgressive) and not is_enabled(w.step)


# ---------------------------------------------------------------- gliding (Skyborne)
def race_setup(race_file, race_id, name="Skyborne"):
    def setup(env):
        env.MOCK.race = env.L.eval('{"%s", "%s", %d}' % (name, race_file, race_id))
    return setup


def glide_env(race_file="Skyborne", race_id=94):
    return Env(setup=race_setup(race_file, race_id))


def glide_from_run(e):
    e.run_line(3, 7)
    e.MOCK.falling = True
    e.run_line(3, 15)


def t_gl1_skyborne_by_race_file():
    e = glide_env("Skyborne", 94)
    assert e.ns.CanGlide() is True
    e.run_line(3, 7)
    run_before = e.totals()["run"]
    e.MOCK.falling = True
    e.run_line(3, 15)
    approx(e.totals()["glide"], 45, 4, "glide")
    approx(e.totals()["run"], run_before, 0.001, "run unchanged by glide")
    approx(e.session()["glide"], 45, 4, "session glide")


def t_gl2_skyborne_by_race_id():
    for rid in (95, 96):
        e = glide_env("SomethingElse", rid)
        assert e.ns.CanGlide() is True, rid
        glide_from_run(e)
        approx(e.totals()["glide"], 45, 4, "glide %d" % rid)
        assert e.totals()["run"] < 30, e.totals()


def t_gl3_glide_does_not_fire_milestones():
    for cmds in ((), ("milestone progressive",)):
        e = Env(setup=race_setup("Skyborne", 94))
        for c in cmds:
            e.slash(c)
        e.ns.char["run"] = FIVE_MI - 10 if not cmds else MI - 10
        e.MOCK.falling = True
        e.run_line(5, 15)
        assert e.totals()["glide"] > 50
        assert sent(e) == [] and sounds(e) == [], (sent(e), sounds(e))
        assert not any("Milestone!" in m for m in e.chat())
        approx(e.ns.OnFoot(e.ns.char), (FIVE_MI - 10) if not cmds else (MI - 10), 0.001, "on foot")


def t_gl4_jump_while_running_stays_run():
    e = glide_env()
    e.run_line(3, 7)
    e.MOCK.falling = True
    e.run_line(2, 7)  # jumping: falling but the ground speed is kept
    e.MOCK.falling = False
    e.run_line(2, 7)
    only(e, "run", 49, 3)


def t_gl5_glide_from_standstill():
    e = glide_env()
    e.MOCK.speed = 0
    for _ in range(10):
        e.step()
    e.MOCK.falling = True
    e.run_line(3, 15)
    approx(e.totals()["glide"], 45, 4, "glide")
    assert e.totals()["run"] == 0 and e.totals()["walk"] == 0, e.totals()


def t_gl6_landing_sample_is_glide():
    e = glide_env()
    e.MOCK.falling = True
    e.run_line(1.1, 15)  # ends between samples, leaving distance in flight
    e.MOCK.falling = False
    e.MOCK.speed = 0
    for _ in range(20):
        e.step()
    only(e, "glide", 16.5, 2)
    e.run_line(2, 7)  # back on the ground: run again
    assert e.totals()["run"] > 10


def t_gl7_human_never_glides():
    e = Env()
    assert e.ns.CanGlide() is False
    e.run_line(3, 7)
    e.MOCK.falling = True
    e.run_line(3, 15)
    assert e.totals()["glide"] == 0
    approx(e.totals()["run"], 66, 4, "run")


def t_gl8_secret_race():
    def setup(env):
        env.MOCK.race = env.L.eval('{MOCK.SECRET, MOCK.SECRET, MOCK.SECRET}')
    e = Env(setup=setup)
    assert e.ns.CanGlide() is False
    glide_from_run(e)
    assert e.totals()["glide"] == 0
    e.slash("debug")
    e.slash("")
    e.G.HowFarHaveIBeenFrame._scripts.OnEnter(e.G.HowFarHaveIBeenFrame)
    # a secret id with a readable non-Skyborne file, and a missing UnitRace, also stay false
    e2 = Env(setup=lambda env: setattr(env.MOCK, "race", env.L.eval('{"Human", "Human", MOCK.SECRET}')))
    assert e2.ns.CanGlide() is False
    e3 = Env(setup=lambda env: env.L.execute("UnitRace = nil"))
    assert e3.ns.CanGlide() is False
    e3.slash("debug")


def t_gl9_old_data_and_reset():
    e = Env(start=False)
    e.G.HowFarHaveIBeenDB = e.L.eval(
        '{version=1, settings={}, chars={["Tester-Forever"]={walk=1,run=2,swim=3,mount=4,ghost=5,firstSeen=5}}}')
    e.fire("ADDON_LOADED", ADDON)
    e.fire("PLAYER_LOGIN")
    assert e.ns.char.glide == 0
    assert e.ns.GetAccountTotals().glide == 0
    assert e.ns.GetSessionTotals().glide == 0
    e.ns.char.glide = 50
    approx(e.ns.GetAccountTotals().glide, 50, 0.001, "account glide")
    assert e.ns.Total(e.ns.char) == 1 + 2 + 3 + 4 + 5 + 50
    e.ns.ResetCharTotals()
    assert e.ns.char.glide == 0 and e.G.HowFarHaveIBeenDB.chars["Tester"].glide == 0


def tooltip_for(e):
    e.G.HowFarHaveIBeenFrame._scripts.OnEnter(e.G.HowFarHaveIBeenFrame)
    return e.tooltip()


def t_gl10_tooltip_summary_debug():
    sky = glide_env()
    tip = tooltip_for(sky)
    assert any(l.startswith("Glided\t") for l in tip), tip
    assert tip.index([l for l in tip if l.startswith("Glided\t")][0]) == tip.index([l for l in tip if l.startswith("Swam\t")][0]) + 1
    assert not any(l.startswith("All characters (glided)") for l in tip), tip
    sky.slash("")
    assert any("glided" in m for m in sky.chat()), sky.chat()
    sky.slash("debug")
    assert any("Glide: can glide yes" in m for m in sky.chat()), sky.chat()
    glide_from_run(sky)
    tip = tooltip_for(sky)
    assert any(l.startswith("All characters (glided)") for l in tip), tip
    human = Env()
    glide_from_run(human)
    tip = tooltip_for(human)
    assert not any("Glided" in l or "glided" in l for l in tip), tip
    human.slash("")
    assert not any("glided" in m for m in human.chat())
    assert any(m.endswith("Swam 0.00 mi, rode 0.00 mi, as a ghost 0.00 mi") for m in human.chat()), human.chat()
    human.slash("debug")
    assert any("Glide: can glide no" in m for m in human.chat()), human.chat()
    # a Human on an account with glide data from another character sees the combined line, not "Glided"
    human.ns.char.glide = 0
    human.G.HowFarHaveIBeenDB.chars["Other-Forever"] = human.L.eval('{walk=0,run=0,swim=0,glide=99,mount=0,ghost=0}')
    tip = tooltip_for(human)
    assert any(l.startswith("All characters (glided)") for l in tip), tip
    assert not any(l.startswith("Glided\t") for l in tip), tip


# ---------------------------------------------------------------- speed readout

def speed_text(e):
    fs = e.ns.UI_SpeedText
    return fs._text, fs._shown


def t_sp1_format_speed():
    e = Env()
    f = e.ns.FormatSpeed
    assert f(7, "percent") == "100%", f(7, "percent")
    assert f(7, "yards") == "7.0 yd/s", f(7, "yards")
    assert f(7, "mph") == "14.3 mph", f(7, "mph")
    assert f(7, "kmh") == "23.0 km/h", f(7, "kmh")
    assert f(15, "percent") == "214%", f(15, "percent")
    assert f(0, "percent") == "0%", f(0, "percent")
    assert f(None, "percent") == "--" and f(None, "mph") == "--"
    assert f(7, "furlongs") == "100%" and f(7, None) == "100%"


def t_sp2_defaults_and_repair():
    e = Env()
    s = settings_of(e)
    assert s.showSpeed is True and s.speedFormat == "percent"
    for bad_show in ('"yes"', "1", "nil"):
        e.G.HowFarHaveIBeenDB = e.L.eval('{settings={showSpeed=%s}}' % bad_show)
        e.fire("ADDON_LOADED", ADDON)
        assert settings_of(e).showSpeed is True, bad_show
    e.G.HowFarHaveIBeenDB = e.L.eval('{settings={showSpeed=false}}')
    e.fire("ADDON_LOADED", ADDON)
    assert settings_of(e).showSpeed is False
    for bad in ('"bogus"', "5", "nil"):
        e.G.HowFarHaveIBeenDB = e.L.eval('{settings={speedFormat=%s}}' % bad)
        e.fire("ADDON_LOADED", ADDON)
        assert settings_of(e).speedFormat == "percent", bad
    e.G.HowFarHaveIBeenDB = e.L.eval('{settings={speedFormat="kmh"}}')
    e.fire("ADDON_LOADED", ADDON)
    assert settings_of(e).speedFormat == "kmh"


def t_sp3_panel_speed_text():
    e = Env()
    assert e.ns.ReadSpeed() == 0
    e.MOCK.speed = 7
    e.run_line(0.3, 7)
    assert speed_text(e) == ("100%", True), speed_text(e)
    e.MOCK.speed = 14
    e.step(0.25)  # more than the 0.2 s speed interval
    assert speed_text(e)[0] == "200%", speed_text(e)
    settings_of(e).speedFormat = "yards"
    e.step(0.25)
    assert speed_text(e)[0] == "14.0 yd/s", speed_text(e)


def t_sp4_secret_speed_shows_dashes():
    e = Env()
    e.MOCK.secretSpeed = True
    for _ in range(10):
        e.step(0.25)
    assert e.ns.ReadSpeed() is None
    assert speed_text(e) == ("--", True), speed_text(e)
    e.ns.UI_Refresh()
    assert speed_text(e)[0] == "--"


def t_sp5_hidden_when_off():
    e = Env()
    e.slash("speed off")
    assert settings_of(e).showSpeed is False and speed_text(e)[1] is False
    e.MOCK.speed = 7
    e.step(0.3)
    assert speed_text(e)[1] is False
    e.slash("speed on")
    assert speed_text(e) == ("100%", True), speed_text(e)


def t_sp6_slash():
    e = Env()
    s = settings_of(e)
    e.slash("speed off")
    assert s.showSpeed is False and any("Speed display off." in m for m in e.chat())
    e.slash("speed on")
    assert s.showSpeed is True and any("Speed display on (percent)." in m for m in e.chat())
    e.slash("speed off")
    for word in ("yards", "mph", "kmh", "percent"):
        s.showSpeed = False
        e.slash("speed " + word)
        assert s.speedFormat == word and s.showSpeed is True, word
        assert any(("Speed display on (%s)." % word) in m for m in e.chat())
    e.MOCK.speed = 7
    e.slash("speed mph")
    assert speed_text(e)[0] == "14.3 mph", speed_text(e)
    n = len(e.chat())
    e.slash("speed")
    e.slash("speed bogus")
    usage = [m for m in e.chat()[n:] if "Usage: /howfar speed on|off|percent|yards|mph|kmh" in m]
    assert len(usage) == 2, e.chat()[n:]
    assert s.speedFormat == "mph" and s.showSpeed is True
    n = len(e.chat())
    e.slash("help")
    assert any("speed" in m and "kmh" in m for m in e.chat()[n:])


def t_sp7_options_window():
    e = opened()
    w = widgets(e)
    s = settings_of(e)
    assert is_checked(w.showSpeed) and is_checked(w.speedPercent)
    for r in (w.speedPercent, w.speedYards, w.speedMph, w.speedKmh):
        assert is_enabled(r)
    e.MOCK.speed = 7
    click(w.speedKmh)
    assert s.speedFormat == "kmh" and is_checked(w.speedKmh) and not is_checked(w.speedPercent)
    assert speed_text(e)[0] == "23.0 km/h", speed_text(e)
    click(w.speedYards)
    assert s.speedFormat == "yards" and is_checked(w.speedYards) and not is_checked(w.speedKmh)
    click(w.speedMph)
    assert s.speedFormat == "mph" and speed_text(e)[0] == "14.3 mph"
    click(w.speedPercent)
    assert s.speedFormat == "percent" and speed_text(e)[0] == "100%"
    click(w.showSpeed)
    assert s.showSpeed is False and speed_text(e)[1] is False
    for r in (w.speedPercent, w.speedYards, w.speedMph, w.speedKmh):
        assert not is_enabled(r)
    click(w.speedKmh)  # disabled radios ignore clicks
    assert s.speedFormat == "percent"
    click(w.showSpeed)
    assert s.showSpeed is True and speed_text(e)[1] is True
    assert all(is_enabled(r) for r in (w.speedPercent, w.speedYards, w.speedMph, w.speedKmh))


def t_sp8_options_refresh_from_settings():
    e = Env()
    e.slash("speed mph")
    e.slash("options")
    w = widgets(e)
    assert is_checked(w.showSpeed) and is_checked(w.speedMph) and not is_checked(w.speedPercent)
    # A slash change while the window is open updates it at once.
    e.slash("speed kmh")
    assert is_checked(w.speedKmh) and not is_checked(w.speedMph)
    e.slash("speed off")
    assert not is_checked(w.showSpeed) and not is_enabled(w.speedKmh)
    # Changes made while hidden show up on the next open.
    e.slash("options")
    e.slash("speed yards")
    e.slash("options")
    assert is_checked(w.showSpeed) and is_checked(w.speedYards) and is_enabled(w.speedYards)


# ---------------------------------------------------------------- distance report
MI = 1760


def report_env(**cats):
    e = Env()
    for k, v in cats.items():
        e.ns.char[k] = v * MI
    return e


def lines_of(e):
    r = e.ns.BuildReport()
    return [r[i] for i in range(1, len(r) + 1)]


def sent_msgs(e):
    return [m for m, _ in sent(e)]


def settle(e, seconds=3.0):
    """Let paced guild sends (C_Timer callbacks) run."""
    for _ in range(int(round(seconds / DT))):
        e.step()


ALL_CATS = dict(run=3, walk=2, swim=0.5, glide=1.25, mount=10, ghost=0.25)
ALL_LINES = ["Tester's travels:", "On foot: 5.00 mi", "Ran: 3.00 mi", "Walked: 2.00 mi",
             "Swam: 0.50 mi", "Glided: 1.25 mi", "Rode: 10.00 mi", "As a ghost: 0.25 mi"]


def t_rp01_build_all_categories():
    e = report_env(**ALL_CATS)
    assert lines_of(e) == ALL_LINES, lines_of(e)
    assert all("|" not in l and not l.startswith(" ") and len(l) < 255 for l in lines_of(e))


def t_rp02_only_one_on_foot_category():
    e = report_env(run=3)
    assert lines_of(e) == ["Tester's travels:", "On foot: 3.00 mi"], lines_of(e)
    e = report_env(walk=2)
    assert lines_of(e) == ["Tester's travels:", "On foot: 2.00 mi"], lines_of(e)
    e = report_env()
    assert lines_of(e) == ["Tester's travels:", "On foot: 0.00 mi"], lines_of(e)


def t_rp03_ran_and_walked_both():
    e = report_env(run=3, walk=2)
    assert lines_of(e) == ["Tester's travels:", "On foot: 5.00 mi", "Ran: 3.00 mi", "Walked: 2.00 mi"], lines_of(e)
    e = report_env(run=1, swim=1, mount=2)
    assert lines_of(e) == ["Tester's travels:", "On foot: 1.00 mi", "Swam: 1.00 mi", "Rode: 2.00 mi"], lines_of(e)
    e = report_env(ghost=1)
    assert lines_of(e)[-1] == "As a ghost: 1.00 mi", lines_of(e)


def t_rp05_units():
    e = report_env(run=1, walk=1)
    e.slash("units km")
    assert lines_of(e) == ["Tester's travels:", "On foot: 3.22 km", "Ran: 1.61 km", "Walked: 1.61 km"], lines_of(e)
    e.slash("units yards")
    assert lines_of(e) == ["Tester's travels:", "On foot: 3,520 yd", "Ran: 1,760 yd", "Walked: 1,760 yd"], lines_of(e)


def t_rp06_glide_only_when_nonzero():
    e = report_env(run=1)
    e.MOCK.race = e.L.eval('{"Skyborne", "Skyborne", 95}')
    assert not any(l.startswith("Glided") for l in lines_of(e))
    e.ns.char["glide"] = 2 * MI
    assert lines_of(e)[-1] == "Glided: 2.00 mi", lines_of(e)
    e = report_env(run=1)
    assert not any(l.startswith("Glided") for l in lines_of(e))


def t_rp07_long_name_header():
    e = report_env(**ALL_CATS)
    e.MOCK.surname = "A" * 400
    ls = lines_of(e)
    assert len(ls) == len(ALL_LINES) and all(len(l) < 255 for l in ls), [len(l) for l in ls]
    assert ls[0].startswith("Tester AAAA") and ls[0].endswith("'s travels:"), ls[0]
    assert ls[1:] == ALL_LINES[1:]
    e.MOCK.surname = "A" * 100
    assert lines_of(e)[0] == "Tester " + "A" * 100 + "'s travels:"


def panel_click(e, button="LeftButton", ctrl=False):
    panel = e.G.HowFarHaveIBeenFrame
    e.MOCK.ctrl = ctrl
    e.MOCK.hardware = True
    try:
        panel._scripts.OnMouseDown(panel, button)
        panel._scripts.OnMouseUp(panel, button)
    finally:
        e.MOCK.hardware = False


def t_rp08_ctrl_click_posts_once():
    e = report_env(**ALL_CATS)
    panel_click(e, ctrl=True)
    settle(e)
    s = sent(e)
    assert s == [(l, "GUILD") for l in ALL_LINES], s
    assert s == [(l, "GUILD") for l in lines_of(e)]
    assert any("Posting your distance report to guild chat." in m for m in e.chat()), e.chat()


def t_rp09_plain_and_right_click_send_nothing():
    e = report_env(run=3)
    panel_click(e, "LeftButton", ctrl=False)
    assert sent(e) == [] and e.G.HowFarHaveIBeenOptions is None
    panel_click(e, "RightButton", ctrl=False)
    assert sent(e) == [] and e.G.HowFarHaveIBeenOptions._shown is True


def t_rp10_drag_never_posts():
    e = report_env(run=3)
    panel = e.G.HowFarHaveIBeenFrame
    e.MOCK.ctrl = True
    panel._scripts.OnMouseDown(panel, "LeftButton")
    panel._scripts.OnDragStart(panel)
    panel._scripts.OnMouseUp(panel, "LeftButton")
    panel._scripts.OnDragStop(panel)
    assert sent(e) == []
    # the next plain click after the drag posts again
    panel_click(e, ctrl=True)
    settle(e)
    assert len(sent(e)) == 2
    # drag stop before mouse up also posts nothing
    e.MOCK.time = e.MOCK.time + 20
    panel._scripts.OnMouseDown(panel, "LeftButton")
    panel._scripts.OnDragStart(panel)
    panel._scripts.OnDragStop(panel)
    panel._scripts.OnMouseUp(panel, "LeftButton")
    assert len(sent(e)) == 2


def t_rp11_not_in_guild():
    e = report_env(run=3)
    e.MOCK.inGuild = False
    panel_click(e, ctrl=True)
    assert sent(e) == []
    chat = e.chat()
    i = [n for n, m in enumerate(chat) if m.endswith("Not in a guild, so only you see this:")]
    assert len(i) == 1, chat
    got = chat[i[0] + 1:i[0] + 1 + len(lines_of(e))]
    assert [m.split(" ", 1)[1] for m in got] == lines_of(e), chat
    # no cooldown was started: joining a guild lets the next report post at once
    e.MOCK.inGuild = True
    panel_click(e, ctrl=True)
    settle(e)
    assert len(sent(e)) == 2


def t_rp12_combat_queued():
    e = report_env(**ALL_CATS)
    e.MOCK.inCombat = True
    panel_click(e, ctrl=True)
    assert sent(e) == []
    e.MOCK.inCombat = False
    e.fire("PLAYER_REGEN_ENABLED")
    settle(e)
    assert any("Report will post to guild when combat ends." in m for m in e.chat()), e.chat()
    assert sent_msgs(e) == ALL_LINES, sent(e)
    e.fire("PLAYER_REGEN_ENABLED")
    settle(e)
    assert len(sent(e)) == len(ALL_LINES)
    assert not any("Posting your distance report" in m for m in e.chat())


def t_rp13_cooldown():
    e = report_env(run=3)
    panel_click(e, ctrl=True)
    settle(e, 1)
    n = len(sent(e))
    assert n == 2  # header + On foot: the cooldown is per report, not per line
    e.MOCK.time = e.MOCK.time + 2.5
    panel_click(e, ctrl=True)
    settle(e, 1)
    assert len(sent(e)) == n
    assert any("You can post another report in 7 s." in m for m in e.chat()), e.chat()
    e.MOCK.time = e.MOCK.time + 6.5
    panel_click(e, ctrl=True)
    settle(e)
    assert len(sent(e)) == 2 * n


def t_rp14_slash_report_and_help():
    e = report_env(run=3)
    e.slash("report")
    settle(e)
    assert sent(e) == [("Tester's travels:", "GUILD"), ("On foot: 3.00 mi", "GUILD")], sent(e)
    e.slash("help")
    assert any("report - post your distances to guild chat" in m for m in e.chat()), e.chat()


def t_rp15_tooltip_hint_and_milestones_unchanged():
    e = Env()
    panel = e.G.HowFarHaveIBeenFrame
    panel._scripts.OnEnter(panel)
    tip = e.tooltip()
    i = [n for n, l in enumerate(tip) if l.startswith("Drag to move")][0]
    assert tip[i + 1] == "Ctrl+click: post report to guild", tip


def t_rp16_not_ready():
    e = Env(start=False)
    e.ns.PostReport()
    assert sent(e) == []


# ---------------------------------------------------------------- paced guild sending
def sent_entries(e):
    return [e.MOCK.sent[i] for i in range(1, len(e.MOCK.sent) + 1)]


def assert_spaced(e, spacing=0.25):
    ent = sent_entries(e)
    for a, b in zip(ent, ent[1:]):
        assert b.time - a.time >= spacing - 1e-9, (a.msg, a.time, b.msg, b.time)


def assert_all_from_timer(e):
    assert all(x.fromTimer is True for x in sent_entries(e)), sent(e)


def t_pg01_report_paced_in_order_from_timer():
    e = report_env(**ALL_CATS)
    panel_click(e, ctrl=True)
    assert len(sent(e)) == 0
    settle(e)
    assert sent_msgs(e) == lines_of(e) == ALL_LINES, sent(e)
    assert_all_from_timer(e)
    assert_spaced(e)


def t_pg02_milestone_sent_from_timer():
    e = ms_env()
    e.run_line(3, 7)
    assert len(sent(e)) == 1 and "5 miles" in sent(e)[0][0], sent(e)
    # fromTimer is False for any send made synchronously from OnUpdate
    assert_all_from_timer(e)


def t_pg03_milestone_then_report_fifo_and_spacing():
    e = ms_env()
    e.run_line(3, 7)
    e.MOCK.speed = 0
    e.ns.PostReport()  # straight after the milestone, no gap
    settle(e)
    msgs = sent_msgs(e)
    assert msgs[0] == "Tester has travelled 5 miles on foot!", msgs
    assert msgs[1:] == lines_of(e), msgs
    assert len(msgs) == 1 + len(lines_of(e))
    assert_all_from_timer(e)
    assert_spaced(e)


def t_pg04_combat_after_first_line():
    e = report_env(**ALL_CATS)
    panel_click(e, ctrl=True)
    for _ in range(100):
        e.step()
        if len(sent(e)) >= 1:
            break
    assert len(sent(e)) == 1, sent(e)
    e.MOCK.inCombat = True
    settle(e, 3)
    assert len(sent(e)) == 1, sent(e)
    e.MOCK.inCombat = False
    e.fire("PLAYER_REGEN_ENABLED")
    assert len(sent(e)) == 1  # nothing synchronous
    settle(e)
    assert sent_msgs(e) == ALL_LINES, sent(e)
    assert_all_from_timer(e)
    assert_spaced(e)


def t_pg05_chat_lockdown_holds_then_retry():
    e = report_env(**ALL_CATS)
    e.MOCK.chatLockdown = True
    panel_click(e, ctrl=True)
    settle(e, 3)
    assert sent(e) == []
    e.MOCK.chatLockdown = False
    settle(e, 8)
    assert sent_msgs(e) == ALL_LINES, sent(e)
    assert_all_from_timer(e)
    assert_spaced(e)
    # a lockdown that starts mid-report holds the rest; the retry finishes it in order
    e = report_env(**ALL_CATS)
    panel_click(e, ctrl=True)
    for _ in range(100):
        e.step()
        if len(sent(e)) >= 2:
            break
    got = len(sent(e))
    assert 2 <= got < len(ALL_LINES)
    e.MOCK.chatLockdown = True
    settle(e, 3)
    assert len(sent(e)) == got
    e.MOCK.chatLockdown = False
    settle(e, 12)
    assert sent_msgs(e) == ALL_LINES, sent(e)
    assert_all_from_timer(e)
    assert_spaced(e)


def t_pg06_blocked_action_diagnostics():
    e = report_env(run=3)
    e.slash("debug")
    assert any("Last blocked action: none" in m for m in e.chat()), e.chat()
    panel_click(e, ctrl=True)
    settle(e, 1)
    assert len(sent(e)) == 2
    e.fire("ADDON_ACTION_BLOCKED", "SomeOtherAddon", "SendChatMessage")
    assert e.ns.lastBlocked is None
    e.fire("ADDON_ACTION_BLOCKED", ADDON, "SendChatMessage")
    lb = e.ns.lastBlocked
    assert lb.func == "SendChatMessage" and lb.event == "ADDON_ACTION_BLOCKED", lb
    assert lb.msg == "On foot: 3.00 mi", lb.msg

    def held():
        return [m for m in e.chat() if "it will post on your next key press" in m]

    assert not any("refused that message" in m for m in e.chat()), e.chat()
    assert len(held()) == 1, e.chat()
    settle(e, 3)
    assert len(sent(e)) == 2  # held: timers never re-send it
    e.G.PressKey("MoveForwardStart")  # ...a key press does
    assert sent_msgs(e)[2:] == ["On foot: 3.00 mi"], sent(e)
    e.fire("ADDON_ACTION_FORBIDDEN", ADDON, "SendChatMessage")
    assert len(held()) == 1, e.chat()  # printed once per session
    assert e.ns.lastBlocked.event == "ADDON_ACTION_FORBIDDEN"
    # a block with no recent guild send is recorded but not attributed
    e.MOCK.time = e.MOCK.time + 100
    e.fire("ADDON_ACTION_BLOCKED", ADDON, "Foo")
    assert e.ns.lastBlocked.msg is None and len(held()) == 1
    e.slash("debug")
    assert any("Last blocked action: Foo (ADDON_ACTION_BLOCKED), 0 s ago" in m for m in e.chat()), e.chat()


def t_pg07_fallback_without_c_timer():
    e = Env(setup=lambda e: setattr(e.G, "C_Timer", None))
    e.ns.char["run"] = 3 * MI
    e.ns.char["swim"] = 1 * MI
    panel_click(e, ctrl=True)
    settle(e)
    assert len(sent(e)) == 3 and sent_msgs(e) == lines_of(e), sent(e)
    assert_spaced(e)


# ---------------------------------------------------------------- hardware mode
HELD_TEXT = "it will post on your next key press"


def count_chat(e, text):
    return len([m for m in e.chat() if text in m])


def blocked_env(setup=None):
    """A milestone env where timer sends are blocked; the 5-mile message is held."""
    e = Env(setup=setup)
    e.ns.char["run"] = FIVE_MI - 10
    e.MOCK.guildNeedsHardware = True
    e.run_line(3, 7)
    e.MOCK.speed = 0
    return e


def press(e, wait=0.3):
    e.MOCK.time = e.MOCK.time + wait
    e.G.PressKey()


def key_listener(e):
    """The hidden keyboard frame (the only one with an OnKeyDown script)."""
    found = [e.MOCK.frames[i] for i in range(1, len(e.MOCK.frames) + 1)
             if e.MOCK.frames[i]._scripts.OnKeyDown]
    assert len(found) == 1, found
    f = found[0]
    assert f._keyboard
    return f


def key_log(e):
    return [e.MOCK.keyLog[i] for i in range(1, len(e.MOCK.keyLog) + 1)]


def t_hw01_blocked_timer_send_waits_for_key():
    e = blocked_env()
    assert len(e.MOCK.sent) == 0 and len(e.MOCK.blockedSends) == 1
    assert count_chat(e, HELD_TEXT) == 1, e.chat()
    assert not any("Guild chat blocked that message" in m for m in e.chat())
    assert key_listener(e)._shown is True
    settle(e, 8)
    assert len(e.MOCK.sent) == 0 and len(e.MOCK.blockedSends) == 1
    e.G.PressKey()
    assert len(sent(e)) == 1 and "5 miles" in sent(e)[0][0], sent(e)
    assert e.MOCK.sent[1].hardware is True
    assert key_listener(e)._shown is False
    press(e)
    press(e)
    assert len(sent(e)) == 1 and len(e.MOCK.blockedSends) == 1
    assert count_chat(e, HELD_TEXT) == 1


def t_hw02_blocked_event_deferred():
    e = Env()
    e.ns.char["run"] = FIVE_MI - 10
    e.MOCK.blockDeferred = True
    e.MOCK.guildNeedsHardware = True
    e.run_line(3, 7)
    e.MOCK.speed = 0
    settle(e, 1)
    assert len(e.MOCK.sent) == 0 and len(e.MOCK.blockedSends) == 1
    assert count_chat(e, HELD_TEXT) == 1, e.chat()
    assert key_listener(e)._shown is True
    settle(e, 5)
    assert len(e.MOCK.sent) == 0 and len(e.MOCK.blockedSends) == 1
    e.G.PressKey()
    assert len(sent(e)) == 1 and e.MOCK.sent[1].hardware is True
    assert key_listener(e)._shown is False
    press(e)
    assert len(sent(e)) == 1


def t_hw03_ctrl_click_then_one_line_per_key_press():
    e = blocked_env()
    e.G.PressKey()
    assert len(sent(e)) == 1
    for k, v in ALL_CATS.items():
        e.ns.char[k] = v * MI
    e.MOCK.time = e.MOCK.time + 20
    panel_click(e, ctrl=True)
    lines = lines_of(e)
    assert sent_msgs(e)[1:] == lines[:1], sent(e)
    assert e.MOCK.sent[2].hardware is True
    assert key_listener(e)._shown is True  # the rest of the report waits
    settle(e, 3)
    assert len(sent(e)) == 2  # timers send nothing in key mode
    for i in range(1, len(lines)):
        press(e)
        assert sent_msgs(e)[1:] == lines[:i + 1], sent(e)
        e.G.PressKey()  # same instant: nothing more
        assert len(sent(e)) == 2 + i
    assert sent_msgs(e)[1:] == lines
    assert key_listener(e)._shown is False
    ent = sent_entries(e)
    for a, b in zip(ent, ent[1:]):
        assert b.time - a.time >= 0.25 - 1e-9


def t_hw04_dropped_after_three_attempts():
    e = Env()
    e.ns.char["run"] = FIVE_MI - 10
    e.MOCK.blockAll = True
    e.run_line(3, 7)
    e.MOCK.speed = 0
    for _ in range(6):
        press(e)
    assert len(e.MOCK.blockedSends) == 3, len(e.MOCK.blockedSends)
    assert len(e.MOCK.sent) == 0
    assert count_chat(e, "Couldn't post to guild chat: ") == 1, e.chat()
    assert count_chat(e, "5 miles") >= 1
    assert key_listener(e)._shown is False
    for _ in range(3):
        press(e)
    settle(e, 8)
    assert len(e.MOCK.blockedSends) == 3 and count_chat(e, "Couldn't post") == 1


def t_hw05_combat_hides_listener_and_holds():
    e = blocked_env()
    f = key_listener(e)
    assert f._shown is True
    # Real client order: PLAYER_REGEN_DISABLED fires BEFORE InCombatLockdown()
    # turns true, so the listener must hide on the event itself.
    e.fire("PLAYER_REGEN_DISABLED")
    assert f._shown is False
    e.MOCK.inCombat = True
    press(e)
    assert len(e.MOCK.sent) == 0
    e.ns.PostReport()  # queueing more mid-combat must not bring it back
    assert f._shown is False
    e.MOCK.inCombat = False
    e.fire("PLAYER_REGEN_ENABLED")
    assert f._shown is True
    press(e)
    assert len(sent(e)) == 1 and e.MOCK.sent[1].hardware is True
    assert "5 miles" in sent(e)[0][0], sent(e)
    lines = lines_of(e)
    for _ in range(len(lines)):
        assert f._shown is True  # report lines still waiting
        press(e)
    assert sent_msgs(e)[1:] == lines, sent(e)
    assert f._shown is False


def t_hw06_key_press_with_nothing_waiting():
    e = Env()
    f = key_listener(e)
    assert f._shown is False
    e.G.PressKey()
    assert len(e.MOCK.sent) == 0 and len(e.MOCK.blockedSends) == 0
    assert f._shown is False
    # key mode active but the queue is empty: still hidden, nothing sent
    e = blocked_env()
    press(e)
    assert len(sent(e)) == 1
    e.G.PressKey()
    assert len(sent(e)) == 1 and key_listener(e)._shown is False


def t_hw07_propagate_set_before_every_show():
    e = blocked_env()
    for k, v in ALL_CATS.items():
        e.ns.char[k] = v * MI
    e.MOCK.time = e.MOCK.time + 20
    panel_click(e, ctrl=True)
    for _ in range(10):
        press(e)
    e.MOCK.inCombat = True
    e.fire("PLAYER_REGEN_DISABLED")
    e.MOCK.inCombat = False
    e.fire("PLAYER_REGEN_ENABLED")
    log = key_log(e)
    assert log.count("show") >= 1, log
    for i, v in enumerate(log):
        if v == "show":
            assert i > 0 and log[i - 1] == "prop", log


def t_hw07b_propagate_failure_uses_panel_click():
    def setup(e):
        e.MOCK.propagateFails = True

    e = blocked_env(setup)
    f = key_listener(e)
    assert "show" not in key_log(e)
    assert f._shown is False
    e.G.PressKey()
    assert len(e.MOCK.sent) == 0
    e.slash("debug")
    assert any("Guild chat: waits for a panel click (key listener unavailable)" in m
               and "1 waiting" in m for m in e.chat()), e.chat()
    panel_click(e)
    assert len(sent(e)) == 1 and e.MOCK.sent[1].hardware is True
    assert "show" not in key_log(e)


def t_hw08_debug_shows_guild_mode():
    e = Env()
    e.slash("debug")
    assert any("Guild chat: sent from a timer" in m for m in e.chat()), e.chat()
    e = blocked_env()
    e.slash("debug")
    assert any("Guild chat: waits for a key press (this guild blocked a timer send)" in m
               and "1 waiting" in m for m in e.chat()), e.chat()
    e.G.PressKey()
    e.slash("debug")
    assert any(m.endswith("(this guild blocked a timer send)") for m in e.chat()), e.chat()


def t_hw09_duplicate_block_event_queues_once():
    e = blocked_env()
    e.fire("ADDON_ACTION_BLOCKED", ADDON, "UNKNOWN()")
    e.fire("ADDON_ACTION_FORBIDDEN", ADDON, "UNKNOWN()")
    press(e)
    press(e)
    press(e)
    assert len(sent(e)) == 1, sent(e)
    assert count_chat(e, HELD_TEXT) == 1


def t_hw10_key_mode_persists_per_character_and_guild():
    e = blocked_env()
    assert e.ns.char.guildKeyMode == e.MOCK.guildName == "Test Guild"
    db = e.G.HowFarHaveIBeenDB
    e2 = Env(db=db)
    e2.ns.char["run"] = FIVE_MI - 10
    e2.MOCK.guildNeedsHardware = True
    e2.run_line(3, 7)
    e2.MOCK.speed = 0
    settle(e2, 5)
    assert len(e2.MOCK.blockedSends) == 0, "no timer attempt, so no block warning"
    assert len(e2.MOCK.sent) == 0
    assert count_chat(e2, HELD_TEXT) == 1
    assert key_listener(e2)._shown is True
    e2.G.PressKey()
    assert len(sent(e2)) == 1 and "5 miles" in sent(e2)[0][0]
    assert e2.MOCK.sent[1].hardware is True and e2.MOCK.sent[1].fromTimer is False
    assert len(e2.MOCK.blockedSends) == 0
    assert key_listener(e2)._shown is False
    e2.slash("debug")
    assert any("Guild chat: waits for a key press" in m for m in e2.chat()), e2.chat()


def t_hw11_other_guild_uses_timer_again():
    e = blocked_env()
    db = e.G.HowFarHaveIBeenDB

    def setup(e2):
        e2.MOCK.guildName = "Other Guild"

    e2 = Env(db=db, setup=setup)
    e2.ns.char["run"] = FIVE_MI - 10
    e2.run_line(3, 7)
    e2.MOCK.speed = 0
    settle(e2, 2)
    assert len(e2.MOCK.sent) == 1 and e2.MOCK.sent[1].fromTimer is True
    assert e2.ns.char.guildKeyMode is None
    assert key_listener(e2)._shown is False
    e2.slash("debug")
    assert any("Guild chat: sent from a timer" in m for m in e2.chat()), e2.chat()


def t_hw12_sync_block_attributed_without_time_window():
    def setup(e):
        e.L.execute("local o = C_ChatInfo.SendChatMessage; "
                    "C_ChatInfo.SendChatMessage = function(...) MOCK.time = MOCK.time + 5; return o(...) end")

    e = blocked_env(setup)
    assert len(e.MOCK.blockedSends) == 1 and len(e.MOCK.sent) == 0
    assert count_chat(e, HELD_TEXT) == 1, e.chat()
    assert e.ns.lastBlocked.msg is not None
    e.slash("debug")
    assert any("1 waiting" in m for m in e.chat()), e.chat()
    e.G.PressKey()
    assert len(sent(e)) == 1 and e.MOCK.sent[1].hardware is True


def t_hw13_no_hooksecurefunc_in_addon():
    for fname in ("Core.lua", "UI.lua", "Options.lua"):
        src = open(os.path.join(ADDON_DIR, fname), encoding="utf-8").read()
        assert "hooksecurefunc" not in src, fname


TESTS = [(n[2:], f) for n, f in sorted(globals().items()) if n.startswith("t_") and callable(f)]


def main():
    print("Lua runtime: %s (%s)" % (RUNTIME, lupa_rt.LuaRuntime().eval("_VERSION")))
    failed = 0
    for name, fn in TESTS:
        try:
            fn()
            print("PASS  %s" % name)
        except Exception:
            failed += 1
            print("FAIL  %s" % name)
            traceback.print_exc()
    print("\n%d passed, %d failed" % (len(TESTS) - failed, failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
