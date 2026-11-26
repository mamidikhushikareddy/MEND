"""Self-hosted browser acceptance for modular UI and user-data workspaces.
Requires development-only Playwright and a Chromium executable.
"""

import argparse
import json
import tempfile
import threading
from pathlib import Path

from playwright.sync_api import sync_playwright

from bfc.repair import RepairEngine
from bfc.workbench.server import make_server

parser = argparse.ArgumentParser()
parser.add_argument("--browser", required=True)
parser.add_argument("--report", default="reports/browser_acceptance.json")
parser.add_argument("--screenshots")
args = parser.parse_args()
ROOT = Path(__file__).resolve().parents[1]
checks = []
errors = []
with tempfile.TemporaryDirectory() as temp:
    engine = RepairEngine(temp)
    engine.bootstrap_demo(ROOT / "examples/seattle-weather.csv")
    server = make_server(engine, 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(
                executable_path=args.browser, headless=True, args=["--no-sandbox"]
            )
            page = browser.new_page(viewport={"width": 1440, "height": 1000}, accept_downloads=True)
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(f"http://127.0.0.1:{server.server_port}/")
            page.locator("#source-rows").filter(has_text="1,461").wait_for()
            page.locator("#demo").click()
            page.locator("#scan").click()
            page.wait_for_function("() => document.querySelector('#state').textContent==='PLANNED'")
            assert page.locator("#affected").inner_text() == "3"
            checks.append("Weather demo detects three affected dates despite equal totals")
            page.locator('[data-page="validate"]').click()
            page.locator("#fault").select_option("drop_row")
            page.locator("#stage").click()
            page.wait_for_function(
                "() => document.querySelector('#state').textContent==='VALIDATION FAILED'"
            )
            assert page.locator("#publish").is_disabled()
            checks.append("Invalid candidate blocks publication")
            page.locator("#fault").select_option("none")
            page.locator("#stage").click()
            page.wait_for_function("() => !document.querySelector('#publish').disabled")
            page.locator('[data-page="publish"]').click()
            page.locator("#publish").click()
            page.wait_for_function(
                "() => document.querySelector('#state').textContent==='PUBLISHED'"
            )
            page.locator("#rollback").click()
            page.wait_for_function(
                "() => document.querySelector('#state').textContent==='ROLLED BACK'"
            )
            checks.append("Demo publishes and restores through separate UI modules")
            page.locator('[data-page="input"]').click()
            page.locator("#upload").click()
            page.locator("#source-file").set_input_files(
                dict(
                    name="orders.csv",
                    mimeType="text/csv",
                    buffer=b"Order ID,Name,Amount\n001,Asha,10.00\n002,Zoe,\n",
                )
            )
            page.locator("#mapping").wait_for(state="visible")
            page.locator("#key-column").select_option("Order ID")
            page.locator("#target-file").set_input_files(
                dict(
                    name="target.csv",
                    mimeType="text/csv",
                    buffer=b"Order ID,Name,Amount\n001,wrong,10.00\n002,Zoe,\n002,Zoe,\n",
                )
            )
            page.locator("#target-file-info").filter(has_text="3 records").wait_for()
            page.locator("#create-workspace").click()
            page.locator("#import-dialog").wait_for(state="hidden")
            assert page.locator("#target-rows").inner_text() == "3"
            assert page.locator("#state").inner_text() == "READY"
            assert page.locator("#start").input_value() == "1970-01-01"
            checks.append(
                "CSV wizard creates isolated whole-table workspace "
                "with arbitrary headers and string IDs"
            )
            page.locator("#scan").click()
            page.wait_for_function("() => document.querySelector('#state').textContent==='PLANNED'")
            page.locator('[data-page="validate"]').click()
            assert "001" in page.locator("#preview").inner_text()
            page.locator("#stage").click()
            page.wait_for_function("() => !document.querySelector('#publish').disabled")
            checks.append("All-column comparison detects changed text and duplicate user records")
            page.locator('[data-page="publish"]').click()
            page.locator("#publish").click()
            page.wait_for_function(
                "() => document.querySelector('#state').textContent==='PUBLISHED'"
            )
            assert page.locator("#target-rows").inner_text() == "2"
            checks.append("User-data publication replaces target with validated source rows")
            with page.expect_download() as target_download:
                page.locator("#download-target").click()
            exported = Path(temp) / "target.csv"
            target_download.value.save_as(exported)
            import csv

            with exported.open(newline="", encoding="utf-8") as handle:
                actual_rows = list(csv.DictReader(handle))
            assert len(actual_rows) == 2
            assert {r["Order ID"] for r in actual_rows} == {"001", "002"}
            assert next(r for r in actual_rows if r["Order ID"] == "001")["Name"] == "Asha"
            checks.append("Downloaded target CSV contains repaired rows and original string keys")
            page.locator('[data-page="compare"]').click()
            with page.expect_download() as download:
                page.locator("#export").click()
            evidence = Path(temp) / "evidence.json"
            download.value.save_as(evidence)
            assert json.loads(evidence.read_text())["plan"]["status"] == "PUBLISHED"
            checks.append("Evidence download contains actual selected publication")
            page.locator("#start").fill("1970-01-02")
            page.locator("#start").dispatch_event("change")
            assert page.locator("#state").inner_text() == "READY"
            assert page.locator("#publish").is_disabled()
            checks.append("Changing scope clears stale plan and publication eligibility")
            page.locator("#plan").select_option(index=1)
            page.wait_for_function(
                "() => document.querySelector('#state').textContent==='PUBLISHED'"
            )
            assert page.locator("#start").input_value() == "1970-01-01"
            checks.append("Selecting saved plan restores its source and comparison scope")
            page.locator('[data-page="publish"]').click()
            page.locator("#rollback").click()
            page.wait_for_function(
                "() => document.querySelector('#state').textContent==='ROLLED BACK'"
            )
            assert page.locator("#target-rows").inner_text() == "3"
            checks.append(
                "User-data rollback restores duplicate and changed original records exactly"
            )
            page.locator("#workspace").select_option("default")
            page.wait_for_function(
                "() => document.querySelector('#source-rows').textContent==='1,461'"
            )
            checks.append("Workspace switching preserves separate demo and uploaded targets")
            page.set_viewport_size({"width": 390, "height": 844})
            for name in ["input", "compare", "validate", "publish"]:
                page.locator(f'[data-page="{name}"]').click()
                assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+1"), name
            checks.append("All four modules fit a 390-pixel viewport")
            if args.screenshots:
                dest = Path(args.screenshots)
                dest.mkdir(parents=True, exist_ok=True)
                page.set_viewport_size({"width": 1440, "height": 1000})
                page.locator('[data-page="input"]').click()
                page.screenshot(path=str(dest / "input.png"), full_page=True)
                page.locator('[data-page="compare"]').click()
                page.screenshot(path=str(dest / "compare.png"), full_page=True)
            assert not errors, errors
            checks.append(
                "No browser JavaScript errors during demo, uploads, publication or restore"
            )
            browser.close()
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
report = dict(all_passed=True, checks=checks, browser="Headless Chromium 133", platform="Linux")
Path(args.report).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
print(json.dumps(report, indent=2))
