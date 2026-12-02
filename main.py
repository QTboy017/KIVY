"""
Genus non-DLMS meter simulator - Kivy (PC + Android).
Modes:
  USB debugging / ADB (TCP) : phone TCP server banta hai; PC pe `adb forward` + adb_bridge.py
  USB OTG serial (phone)    : phone ke OTG port pe USB-serial adapter
  COM port (PC)             : desktop pe virtual COM pair (jaise COM4)
Desktop run:  pip install kivy pyserial   ->   python main.py
"""
import queue
import threading
import time

from kivy.app import App
from kivy.clock import Clock
from kivy.core.window import Window
from kivy.metrics import dp, sp
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.button import Button
from kivy.uix.checkbox import CheckBox
from kivy.uix.gridlayout import GridLayout
from kivy.uix.label import Label
from kivy.uix.scrollview import ScrollView
from kivy.uix.spinner import Spinner
from kivy.uix.tabbedpanel import TabbedPanel, TabbedPanelItem
from kivy.uix.textinput import TextInput
from kivy.utils import platform

import simcore as sc

Window.softinput_mode = "below_target"      # keyboard fields ko dhake nahi

MODES = [("USB debugging / ADB (TCP)", "tcp"),
         ("USB OTG serial (phone)", "otg"),
         ("COM port (PC)", "com")]
HINT = {"tcp": "TCP port", "otg": "(auto)", "com": "COM4"}
DEFAULT_ADDR = {"tcp": "5555", "otg": "", "com": "COM4"}


def ti(text="", **kw):
    kw.setdefault("size_hint_y", None)
    kw.setdefault("height", dp(40))
    return TextInput(text=text, multiline=False, write_tab=False, font_size=sp(14), **kw)


class Root(BoxLayout):
    def __init__(self, **kw):
        super().__init__(orientation="vertical", spacing=dp(4), padding=dp(6), **kw)
        self.store = {}
        self.strict = True
        self.stop = None
        self.running = False
        self.loading = False
        self.ready = False
        self.pagevars = []      # (id TextInput, data TextInput)
        self.fields = []        # dict of widgets
        self.logq = queue.Queue()
        self.lines = []

        self._build_top()
        self._build_tabs()
        self.snap()
        self.ready = True
        self.refresh()
        Clock.schedule_interval(self.poll, 0.15)

    # ---------------- UI ----------------
    def _build_top(self):
        r1 = BoxLayout(size_hint_y=None, height=dp(44), spacing=dp(4))
        default = "tcp" if platform == "android" else "com"
        self.mode = Spinner(text=[m[0] for m in MODES if m[1] == default][0],
                            values=[m[0] for m in MODES], font_size=sp(13), size_hint_x=0.5)
        self.addr = ti(DEFAULT_ADDR[default], hint_text=HINT[default], size_hint_x=0.25)
        self.baud = ti("9600", hint_text="baud", size_hint_x=0.25, input_filter="int")
        self.mode.bind(text=self.on_mode)
        for w in (self.mode, self.addr, self.baud):
            r1.add_widget(w)
        self.add_widget(r1)

        r2 = BoxLayout(size_hint_y=None, height=dp(44), spacing=dp(4))
        self.par = Spinner(text="N", values=["N", "E", "O"], size_hint_x=0.2)
        self.chk = CheckBox(active=True, size_hint_x=0.12)
        self.chk.bind(active=lambda i, v: setattr(self, "strict", v))
        lbl = Label(text="Strict auth", font_size=sp(13), size_hint_x=0.28)
        self.btn = Button(text="START", size_hint_x=0.4, background_color=(0.2, 0.7, 0.3, 1))
        self.btn.bind(on_release=lambda *_: self.toggle())
        for w in (self.par, self.chk, lbl, self.btn):
            r2.add_widget(w)
        self.add_widget(r2)

    def _build_tabs(self):
        tp = TabbedPanel(do_default_tab=False, tab_width=dp(110))
        # numeric
        t1 = TabbedPanelItem(text="Numeric")
        col = BoxLayout(orientation="vertical", spacing=dp(4))
        sv = ScrollView()
        self.ff = GridLayout(cols=1, size_hint_y=None, spacing=dp(6))
        self.ff.bind(minimum_height=self.ff.setter("height"))
        sv.add_widget(self.ff)
        col.add_widget(sv)
        bar = BoxLayout(size_hint_y=None, height=dp(44), spacing=dp(4))
        b1 = Button(text="+ field")
        b1.bind(on_release=lambda *_: self.add_field())
        b2 = Button(text="Hex se refresh")
        b2.bind(on_release=lambda *_: self.refresh())
        bar.add_widget(b1)
        bar.add_widget(b2)
        col.add_widget(bar)
        t1.add_widget(col)
        # hex
        t2 = TabbedPanelItem(text="Hex")
        col2 = BoxLayout(orientation="vertical", spacing=dp(4))
        sv2 = ScrollView()
        self.pf = GridLayout(cols=1, size_hint_y=None, spacing=dp(4))
        self.pf.bind(minimum_height=self.pf.setter("height"))
        sv2.add_widget(self.pf)
        col2.add_widget(sv2)
        b3 = Button(text="+ page", size_hint_y=None, height=dp(44))
        b3.bind(on_release=lambda *_: self.add_page("", " ".join(["FF"] * 16)))
        col2.add_widget(b3)
        t2.add_widget(col2)
        # log
        t3 = TabbedPanelItem(text="Log")
        self.logsv = ScrollView()
        self.loglbl = Label(text="", size_hint_y=None, halign="left", valign="top", font_size=sp(11))
        self.loglbl.bind(width=lambda i, w: setattr(i, "text_size", (w, None)),
                         texture_size=lambda i, s: setattr(i, "height", s[1]))
        self.logsv.add_widget(self.loglbl)
        t3.add_widget(self.logsv)

        for t in (t1, t2, t3):
            tp.add_widget(t)
        tp.default_tab = t1
        t2.bind(on_release=lambda *_: self.refresh())
        t1.bind(on_release=lambda *_: self.refresh())
        self.add_widget(tp)

        for pid, d in sc.PAGES:
            self.add_page(pid, d)
        for f in sc.FIELDS:
            self.add_field(f)

    def on_mode(self, inst, text):
        key = dict(MODES)[text]
        self.addr.text = DEFAULT_ADDR[key]
        self.addr.hint_text = HINT[key]

    # ---------------- hex pages ----------------
    def add_page(self, pid, data):
        row = BoxLayout(size_hint_y=None, height=dp(64), spacing=dp(4))
        pv = ti(pid, size_hint_x=None, width=dp(52), hint_text="pg")
        dv = TextInput(text=data, multiline=True, font_size=sp(13), write_tab=False)
        pv.bind(text=lambda *_: self.snap())
        dv.bind(text=lambda *_: self.snap())
        row.add_widget(pv)
        row.add_widget(dv)
        self.pf.add_widget(row)
        self.pagevars.append((pv, dv))

    # ---------------- numeric fields ----------------
    def add_field(self, d=("", "C8", "0", "4", "BE", "1")):
        name, page, off, n, mode, scale = d
        box = BoxLayout(orientation="vertical", size_hint_y=None, height=dp(88), spacing=dp(2))
        r1 = BoxLayout(spacing=dp(4))
        w = {
            "name": ti(name, hint_text="naam", size_hint_x=0.4, size_hint_y=1),
            "val": ti("", hint_text="value (maths chalega)", size_hint_y=1),
        }
        r1.add_widget(w["name"])
        r1.add_widget(w["val"])
        r2 = BoxLayout(spacing=dp(3))
        w["page"] = ti(page, hint_text="page", size_hint_y=1)
        w["off"] = ti(off, hint_text="off", size_hint_y=1, input_filter="int")
        w["n"] = ti(n, hint_text="bytes", size_hint_y=1, input_filter="int")
        w["mode"] = Spinner(text=mode, values=["BE", "LE", "BCD", "ASCII"], size_hint_y=1)
        w["scale"] = ti(scale, hint_text="scale", size_hint_y=1)
        for k in ("page", "off", "n", "mode", "scale"):
            r2.add_widget(w[k])
        box.add_widget(r1)
        box.add_widget(r2)
        self.ff.add_widget(box)
        w["val"].bind(text=lambda *_, w=w: self.apply(w))
        for k in ("page", "off", "n", "mode", "scale"):
            w[k].bind(text=lambda *_: self.refresh())
        self.fields.append(w)
        if self.ready:
            self.refresh()

    def apply(self, w):
        """Numeric value -> page ke hex bytes."""
        if self.loading:
            return
        try:
            if not w["val"].text.strip():
                return
            raw = sc.encode(w["val"].text, w["scale"].text, int(w["n"].text), w["mode"].text)
            pid, o = int(w["page"].text, 16), int(w["off"].text)
            if o + len(raw) > 16:
                self.log("offset + bytes 16 se zyada nahi ho sakte")
                return
            for pv, dv in self.pagevars:
                if pv.text.strip() and int(pv.text, 16) == pid:
                    data = bytearray(bytes.fromhex(dv.text))
                    data[o:o + len(raw)] = raw
                    dv.text = sc.hx(data[:16])
                    return
            self.log("page nahi mila: " + w["page"].text)
        except OverflowError:
            self.log("value itne bytes me nahi aati: bytes badhao")
        except Exception:
            pass

    def refresh(self):
        """Hex bytes -> numeric values."""
        if not self.ready:
            return
        self.snap()
        self.loading = True
        try:
            for w in self.fields:
                try:
                    o, k = int(w["off"].text), int(w["n"].text)
                    raw = self.store[int(w["page"].text, 16)][o:o + k]
                    w["val"].text = sc.decode(raw, w["scale"].text, w["mode"].text)
                except Exception:
                    pass
        finally:
            self.loading = False

    def snap(self):
        st = {}
        for pv, dv in self.pagevars:
            try:
                b = bytes.fromhex(dv.text)
                if len(b) == 16:
                    st[int(pv.text, 16)] = b
            except ValueError:
                pass
        self.store = st

    # ---------------- log ----------------
    def log(self, s):
        self.logq.put(time.strftime("%H:%M:%S.") + "%03d  " % (int(time.time() * 1000) % 1000) + s)

    def poll(self, dt):
        changed = False
        while not self.logq.empty():
            self.lines.append(self.logq.get())
            changed = True
        if changed:
            self.lines = self.lines[-300:]
            self.loglbl.text = "\n".join(self.lines)
            self.logsv.scroll_y = 0

    # ---------------- start/stop ----------------
    def toggle(self):
        if self.running:
            self.stop.set()
            return
        mode = dict(MODES)[self.mode.text]
        try:
            baud = int(self.baud.text or "9600")
        except ValueError:
            baud = 9600
        self.stop = threading.Event()
        self.running = True
        self.btn.text = "STOP"
        self.btn.background_color = (0.8, 0.25, 0.2, 1)
        threading.Thread(target=self._run, args=(mode, self.addr.text.strip(), baud, self.par.text, self.stop),
                         daemon=True).start()

    def _run(self, mode, addr, baud, parity, stop):
        link = None
        try:
            link = sc.open_link(mode, addr, baud, parity, self.log)
            sc.serve(link, lambda: self.store, lambda: self.strict, self.log, stop)
        except Exception as e:
            self.log("ERROR: %s" % e)
        finally:
            try:
                if link:
                    link.close()
            except Exception:
                pass
            self.log("band")
            Clock.schedule_once(self._stopped, 0)

    def _stopped(self, dt):
        self.running = False
        self.btn.text = "START"
        self.btn.background_color = (0.2, 0.7, 0.3, 1)


class MeterSimApp(App):
    title = "Genus Meter Sim"

    def build(self):
        return Root()


if __name__ == "__main__":
    MeterSimApp().run()
