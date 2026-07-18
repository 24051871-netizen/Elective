"""
Selenium OBSERVER / RECORDER for the KIIT elective / K-Explore selection.
================================================================================
YOU are in full control. This tool opens a Chrome window and then only WATCHES:
it does not log in for you, does not navigate, and NEVER clicks anything.

While you drive (log in, open the elective page, click radios, etc.) it records:
  * EVERY control available on each page — every WebDynpro button (ct="B"),
    radio (ct="R"), and native button/input — with its id + text + lsdata.
  * EVERY click you make — the element id, its nearest WebDynpro control id,
    tag, text, ct, lsdata and outerHTML — across all nested iframes.
  * The raw HTML of the frame you just clicked in (ground truth).

SAFETY
------
* It clicks NOTHING. All actions are yours.
* Password fields are REDACTED — your password is never recorded or stored.
* You log in yourself in the browser, so this tool never handles your credentials.

USAGE
-----
    python selenium_extract.py
    # a Chrome window opens at the KIIT portal. Log in, go to the elective page,
    # click around. Watch this terminal print what it captures.
    # Press Ctrl+C here (or close the browser) to stop and save the recording.

Output goes to  ./captures/rec_<timestamp>/  :
    clicks.jsonl          every click, full detail
    inventory_###.json    snapshots of all available controls (per frame)
    frame_###.html        raw HTML of the frame at each click
    summary.json          totals + every unique control id/text seen
"""

import os
import json
import time
import collections

from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.chrome.options import Options

PORTAL_URL = "https://kiitportal.kiituniversity.net/irj/portal"
BASE = os.path.dirname(os.path.abspath(__file__))


# --- JS injected into each frame: installs a click listener and drains events.
#     Password values are redacted. Captures the nearest WebDynpro control too.
DRAIN_JS = r"""
if (!window.__rec_installed) {
  window.__rec_installed = true;
  window.__rec_events = [];
  document.addEventListener('click', function (e) {
    try {
      var t = e.target;
      var withId = t;
      while (withId && !withId.id && withId.parentElement) withId = withId.parentElement;
      var ctl = t;
      while (ctl && !(ctl.getAttribute && ctl.getAttribute('ct')) && ctl.parentElement) ctl = ctl.parentElement;
      var isPw = (t.type === 'password') || (t.name === 'j_password') || (t.id === 'logonpassfield');
      window.__rec_events.push({
        t: Date.now(),
        tag: t.tagName,
        id: t.id || '',
        id_closest: withId ? (withId.id || '') : '',
        ct: (ctl && ctl.getAttribute) ? (ctl.getAttribute('ct') || '') : '',
        ct_id: ctl ? (ctl.id || '') : '',
        name: t.name || '',
        text: (t.innerText || '').trim().slice(0, 200),
        lsdata: (ctl && ctl.getAttribute) ? (ctl.getAttribute('lsdata') || '') : '',
        cls: (typeof t.className === 'string' ? t.className : '') || '',
        value: isPw ? '[REDACTED]' : ((t.value || '') + '').slice(0, 80),
        html: isPw ? '[REDACTED]' : (t.outerHTML || '').slice(0, 400)
      });
    } catch (err) {}
  }, true);
}
var evs = window.__rec_events || [];
window.__rec_events = [];
return evs;
"""

# --- JS: snapshot every available control in the current frame.
INVENTORY_JS = r"""
var out = [];
try {
  document.querySelectorAll('[ct]').forEach(function (el) {
    out.push({
      kind: 'ct=' + (el.getAttribute('ct') || ''),
      id: el.id || '',
      tag: el.tagName,
      text: (el.innerText || '').trim().slice(0, 140),
      lsdata: (el.getAttribute('lsdata') || '').slice(0, 220),
      disabled: (el.getAttribute('aria-disabled') || el.disabled || '') + ''
    });
  });
  document.querySelectorAll('button, input, a[role="button"]').forEach(function (el) {
    if (el.type === 'password') return;
    out.push({
      kind: 'native:' + el.tagName.toLowerCase() + (el.type ? (':' + el.type) : ''),
      id: el.id || '',
      tag: el.tagName,
      text: (el.innerText || el.value || '').trim().slice(0, 140),
      lsdata: '',
      disabled: (el.disabled || '') + ''
    });
  });
} catch (err) {}
return out;
"""


def make_driver():
    o = Options()
    o.add_argument("--no-sandbox")
    o.add_argument("--disable-dev-shm-usage")
    o.add_argument("--disable-blink-features=AutomationControlled")
    o.add_experimental_option("excludeSwitches", ["enable-automation"])
    o.add_experimental_option("useAutomationExtension", False)
    o.add_argument("--window-size=1500,980")
    d = webdriver.Chrome(options=o)
    d.execute_script("Object.defineProperty(navigator,'webdriver',{get:()=>undefined})")
    return d


class Recorder:
    def __init__(self, driver, outdir, ts):
        self.d = driver
        self.out = outdir
        self.ts = ts  # run timestamp, prefixed onto every file so runs never collide
        self.clicks_path = os.path.join(outdir, f"{ts}_clicks.jsonl")
        self.seq = 0
        self.click_count = 0
        self.controls_seen = collections.OrderedDict()  # id|text -> {kind,id,text}
        os.makedirs(outdir, exist_ok=True)

    def _write_click(self, ev):
        with open(self.clicks_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(ev) + "\n")

    def _save_inventory(self, inv, frame_path, reason):
        self.seq += 1
        path = os.path.join(self.out, f"{self.ts}_inventory_{self.seq:03d}.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"seq": self.seq, "frame_path": frame_path, "reason": reason,
                       "when": time.strftime("%H:%M:%S"), "controls": inv}, f, indent=2)
        for c in inv:
            key = (c.get("id") or "") + "|" + (c.get("text") or "")
            if key not in self.controls_seen:
                self.controls_seen[key] = c
        return self.seq

    def _save_frame_html(self, seq):
        try:
            html = self.d.find_element(By.TAG_NAME, "body").get_attribute("innerHTML")
            # never persist a login/credential frame
            if 'type="password"' in html.lower() or "j_password" in html or "logonpassfield" in html:
                return
            with open(os.path.join(self.out, f"{self.ts}_frame_{seq:03d}.html"), "w", encoding="utf-8") as f:
                f.write(html)
        except Exception:
            pass

    def traverse(self, path=None, force_inventory=False):
        """DFS the current frame + children: drain clicks, snapshot on demand."""
        path = path or []
        try:
            events = self.d.execute_script(DRAIN_JS) or []
        except Exception:
            events = []

        got_click = False
        for ev in events:
            ev["frame_path"] = path
            self._write_click(ev)
            self.click_count += 1
            got_click = True
            ctl = ev.get("ct_id") or ev.get("id_closest") or ev.get("id")
            ctt = ev.get("ct") or ev.get("tag")
            txt = (ev.get("text") or "").replace("\n", " ")[:60]
            print(f"  CLICK  ct={ctt:<4} id={ctl:<12} '{txt}'  (frame {path})", flush=True)

        if got_click or force_inventory:
            try:
                inv = self.d.execute_script(INVENTORY_JS) or []
            except Exception:
                inv = []
            if inv:
                seq = self._save_inventory(inv, path, "click" if got_click else "periodic")
                if got_click:
                    self._save_frame_html(seq)
                    nbtn = sum(1 for c in inv if c.get("kind", "").startswith("ct=B"))
                    nrad = sum(1 for c in inv if c.get("kind", "").startswith("ct=R"))
                    print(f"    +inventory #{seq}: {len(inv)} controls "
                          f"({nbtn} buttons, {nrad} radios) saved", flush=True)

        # recurse into child iframes
        try:
            n = len(self.d.find_elements(By.TAG_NAME, "iframe"))
        except Exception:
            return
        for i in range(n):
            try:
                self.d.switch_to.frame(i)
                self.traverse(path + [i], force_inventory)
                self.d.switch_to.parent_frame()
            except Exception:
                try:
                    self.d.switch_to.default_content()
                    for idx in path:
                        self.d.switch_to.frame(idx)
                except Exception:
                    return

    def summary(self):
        data = {
            "generated": time.strftime("%Y-%m-%d %H:%M:%S"),
            "total_clicks": self.click_count,
            "unique_controls": list(self.controls_seen.values()),
        }
        with open(os.path.join(self.out, f"{self.ts}_summary.json"), "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        return data


def main():
    run_ts = time.strftime("%Y%m%d_%H%M%S")
    outdir = os.path.join(BASE, "captures", "rec_" + run_ts)
    print("=" * 74)
    print("  KIIT ELECTIVE RECORDER — you drive, I record. I click NOTHING.")
    print("  Password fields are redacted. Log in + navigate + click yourself.")
    print(f"  Saving to: {outdir}")
    print("  Press Ctrl+C here (or close the browser) to stop and save.")
    print("=" * 74)

    driver = make_driver()
    try:
        driver.get(PORTAL_URL)
    except Exception as e:
        print(f"[!] Could not open portal: {e}")
        driver.quit()
        return

    rec = Recorder(driver, outdir, run_ts)
    last_periodic = 0.0
    try:
        while True:
            # detect browser closed
            try:
                _ = driver.window_handles
            except Exception:
                print("\n[*] Browser closed.")
                break
            # every ~10s take a full inventory even without a click
            force = (time.time() - last_periodic) > 10
            if force:
                last_periodic = time.time()
            try:
                driver.switch_to.default_content()
                rec.traverse(force_inventory=force)
            except Exception:
                pass
            time.sleep(0.6)
    except KeyboardInterrupt:
        print("\n[*] Stopping (Ctrl+C).")
    finally:
        s = rec.summary()
        print("-" * 74)
        print(f"[+] Recorded {s['total_clicks']} clicks and "
              f"{len(s['unique_controls'])} unique controls.")
        print(f"[+] Saved to: {outdir}")
        print("-" * 74)
        try:
            driver.quit()
        except Exception:
            pass


if __name__ == "__main__":
    main()
