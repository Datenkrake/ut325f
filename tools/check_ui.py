#!/usr/bin/env python3
"""Check the web UI in a real browser.

The browser is driven against a running instance of the app (the simulator
mode), the console messages are collected and a screenshot is written.

Usage:
    python3 tools/check_ui.py [--port 8766] [--shot /tmp/ui.png]
"""
import argparse
import json
import sys

from playwright.sync_api import sync_playwright


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--shot", default="/tmp/kilo/ut325f-ui.png")
    parser.add_argument("--wait", type=float, default=6.0)
    args = parser.parse_args(argv)

    base = "http://127.0.0.1:%d" % args.port
    problems = []
    requests = []

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 1400, "height": 1000})
        page.on("console", lambda msg: (
            problems.append("console %s: %s" % (msg.type, msg.text))
            if msg.type == "error" else None))
        page.on("pageerror", lambda exc: problems.append("pageerror: %s" % exc))
        page.on("request", lambda request: requests.append(
            (request.url, request.post_data)))

        page.goto(base, wait_until="networkidle")
        page.wait_for_timeout(int(args.wait * 1000))

        # The live values must be filled in.
        values = page.eval_on_selector_all(
            "#values .chan .chan-value",
            "els => els.map(e => e.textContent.trim())")
        print("values:", values)
        if not values or values[0] == "--":
            problems.append("the channel values are empty")

        # The graph must have drawn something.
        drawn = page.evaluate(
            "() => { const c = document.querySelector('#graph canvas');"
            " return c ? c.width + 'x' + c.height : 'no canvas'; }")
        print("graph canvas:", drawn)
        if drawn == "no canvas":
            problems.append("the graph did not draw")

        # The graph must hold the series of the history.
        plotted = page.evaluate(
            "() => { const p = window.__ut325f && window.__ut325f.plot;"
            " return p ? p.data.map(d => d.length) : null; }")
        print("graph series:", plotted)
        if not plotted or not plotted[0]:
            problems.append("the graph has no points")

        # The link banner must show the transport.
        banner = page.inner_text("#link-banner").replace("\n", " ")
        print("banner:", banner.strip())
        if "simulator" not in banner:
            problems.append("the banner does not name the transport")

        # The settings panel must be filled in.
        interval = page.input_value("#set-interval")
        unit = page.input_value("#set-unit")
        print("settings: interval=%s unit=%s" % (interval, unit))
        if interval != "1":
            problems.append("the interval is not shown")

        # The form must not be overwritten while it is edited - the state
        # arrives every few seconds and would wipe the edit.
        page.fill("#set-interval", "7")
        page.wait_for_timeout(7000)
        print("settings after 7 s: interval=%s" % page.input_value("#set-interval"))
        if page.input_value("#set-interval") != "7":
            problems.append("the settings form was overwritten while it was edited")

        # The revert puts the state of the meter back into the form.
        page.click("#btn-revert-settings")
        page.wait_for_timeout(300)
        print("settings after the revert: interval=%s"
              % page.input_value("#set-interval"))
        if page.input_value("#set-interval") != "1":
            problems.append("the revert did not put the state of the meter back")

        # Only the fields the user changed are written.
        page.fill("#set-interval", "4")
        page.wait_for_timeout(200)
        requests.clear()
        page.click("#btn-apply-settings")
        page.wait_for_timeout(2000)
        posts = [item for item in requests if item[0].endswith("/api/device/settings")]
        print("the settings write:", posts)
        if not posts:
            problems.append("the settings were not written")
        else:
            # Only the field the user changed is written - the rest of the
            # form may be a guess when the meter does not answer.
            body = json.loads(posts[0][1] or "{}")
            print("the body of the write:", body)
            if list(body) != ["interval"]:
                problems.append("the write carried more than the changed field")
        interval = page.input_value("#set-interval")
        print("the interval of the meter: %s" % interval)
        if interval != "4":
            problems.append("the interval was not applied")

        # The reset button has to send its request.
        requests.clear()
        page.click("#btn-known-state")
        page.wait_for_timeout(500)
        page.click("#btn-known-state-confirm")
        page.wait_for_timeout(3000)
        posts = [item for item in requests if item[0].endswith("/api/device/known-state")]
        print("the reset:", posts)
        if not posts:
            problems.append("the reset button did not send its request")
        if page.is_visible("#dlg-diff"):
            page.click("#dlg-diff menu button")
            page.wait_for_timeout(200)

        # Every tab must open without an error.
        for tab in ("settings", "recording", "records", "mqtt", "logs"):
            page.click('.tab[data-tab="%s"]' % tab)
            page.wait_for_timeout(150)
            visible = page.is_visible('.tab-page[data-page="%s"]' % tab)
            if not visible:
                problems.append("the tab %s does not open" % tab)

        page.click('.tab[data-tab="settings"]')
        page.wait_for_timeout(200)
        page.screenshot(path=args.shot, full_page=True)
        print("screenshot:", args.shot)

        browser.close()

    if problems:
        print("\nPROBLEMS:")
        for problem in problems:
            print(" -", problem)
        return 1
    print("\nOK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
