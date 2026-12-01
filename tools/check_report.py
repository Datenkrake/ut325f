#!/usr/bin/env python3
"""Check the report of a recording in a real browser.

The report is one file that has to work without a network connection, so
it is opened directly (``file://``) and not through the app.

Usage:
    python3 tools/check_report.py REPORT.html [--shot /tmp/report.png]
"""
import argparse
import sys

from playwright.sync_api import sync_playwright


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("report", help="the report file to open")
    parser.add_argument("--shot", default="/tmp/kilo/ut325f-report.png")
    args = parser.parse_args(argv)

    problems = []

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 1400, "height": 1100})
        page.on("console", lambda msg: (
            problems.append("console %s: %s" % (msg.type, msg.text))
            if msg.type == "error" else None))
        page.on("pageerror", lambda exc: problems.append("pageerror: %s" % exc))

        page.goto("file://" + args.report, wait_until="load")
        page.wait_for_timeout(800)

        # The graph must have drawn something.
        drawn = page.evaluate(
            "() => { const c = document.querySelector('#graph canvas');"
            " return c ? c.width + 'x' + c.height : 'no canvas'; }")
        print("graph canvas:", drawn)
        if drawn == "no canvas":
            problems.append("the graph did not draw")

        # The pointer over the graph must show the values and the time of
        # the meter.
        box = page.eval_on_selector("#graph", "el => { const r = el.getBoundingClientRect();"
                                  " return {x: r.x, y: r.y, w: r.width, h: r.height}; }")
        page.mouse.move(box["x"] + box["w"] * 0.2, box["y"] + box["h"] / 2)
        page.wait_for_timeout(300)
        readout = page.inner_text("#graph-readout").strip()
        print("readout:", readout)
        if "meter " not in readout:
            problems.append("the readout does not show the time of the meter")
        if "--" in readout:
            problems.append("the readout does not show the values")

        # The toggles must switch a channel off.
        series = page.evaluate(
            "() => document.querySelectorAll('#series-toggles input').length")
        print("toggles:", series)
        if series < 4:
            problems.append("the channel toggles are missing")
        else:
            page.eval_on_selector_all(
                "#series-toggles input",
                "els => els.forEach(e => { if (e.checked) e.click(); })")
            page.wait_for_timeout(300)
            left = page.evaluate(
                "() => document.querySelectorAll('#series-toggles input:checked').length")
            if left != 0:
                problems.append("the toggles did not switch the channels off")
            page.eval_on_selector_all(
                "#series-toggles input",
                "els => els.forEach(e => { if (!e.checked) e.click(); })")
            page.wait_for_timeout(300)

        # The wheel must zoom the time axis.
        def x_range():
            return page.evaluate(
                "() => { const s = window.__ut325f.plot.scales.x;"
                " return s.max - s.min; }")

        before = x_range()
        page.mouse.wheel(0, -300)
        page.wait_for_timeout(300)
        after = x_range()
        print("time axis:", before, "->", after)
        if after >= before:
            problems.append("the wheel did not zoom the time axis")
        page.click("#btn-reset-zoom")
        page.wait_for_timeout(300)
        if abs(x_range() - before) > 1:
            problems.append("the reset did not bring the time axis back")

        # The table must page through the records.
        info = page.inner_text("#page-info").strip()
        print("table:", info)
        if not info:
            problems.append("the table says nothing about the records")
        next_disabled = page.eval_on_selector(
            "#btn-next-page", "el => el.disabled")
        if not next_disabled:
            page.click("#btn-next-page")
            page.wait_for_timeout(200)
            after = page.inner_text("#page-info").strip()
            print("table after:", after)
            if after == info:
                problems.append("the table does not page")

        rows = page.eval_on_selector_all("#record-body tr", "els => els.length")
        print("rows on the page:", rows)
        if rows < 1:
            problems.append("the table has no rows")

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
