"""Browser tests of the web UI (Playwright): app shell, Conversions table + file drawer, Coverage page.

A real server runs on a free local port with two real conversions of the sample repository. Nothing leaves
the machine. Skipped when Playwright or a browser is missing: ``pip install -e '.[e2e]'`` and either an
installed Edge/Chrome (default) or ``playwright install chromium``. AAPCONV_E2E_CHANNEL picks the browser
(msedge, chrome or chromium).
"""

from __future__ import annotations

import importlib
import io
import json
import os
import socket
import threading
import time
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from conftest import SAMPLE, SNAPSHOT

pw = pytest.importorskip("playwright.sync_api")
pytest.importorskip("fastapi")
uvicorn = pytest.importorskip("uvicorn")

ROOT = Path(__file__).resolve().parents[1]
COVERAGE = yaml.safe_load((ROOT / "data" / "porting_guide_coverage.yaml").read_text(encoding="utf-8"))


def _zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for p in SAMPLE.rglob("*"):
            if p.is_file():
                zf.write(p, f"legacy-repo/{p.relative_to(SAMPLE).as_posix()}")
    return buf.getvalue()


@pytest.fixture(scope="module")
def live(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[str, Any]]:
    from fastapi.testclient import TestClient

    tmp = tmp_path_factory.mktemp("ui")
    cfg = tmp / "aapconv.yml"
    cfg.write_text(
        f"work_dir: {json.dumps(str(tmp / 'work'))}\nrouting:\n  snapshot: {json.dumps(str(SNAPSHOT))}\n",
        encoding="utf-8",
    )
    env = {"AAPCONV_DATA_DIR": str(tmp / "data"), "AAPCONV_CONFIG": str(cfg)}
    saved = {k: os.environ.get(k) for k in [*env, "AAPCONV_COVERAGE_FILE"]}
    os.environ.update(env)
    os.environ.pop("AAPCONV_COVERAGE_FILE", None)
    import aapconv.web.server as server

    server = importlib.reload(server)
    client = TestClient(server.app)
    data = _zip()
    for name, lob in (("legacy-repo", "Payments"), ("cards-repo", "Cards")):
        r = client.post("/api/jobs/upload", files={"file": (f"{name}.zip", data, "application/zip")}, data={"lob": lob})
        assert r.status_code == 200, r.text
    for _ in range(600):
        if all(j["status"] in ("completed", "failed") for j in client.get("/api/jobs").json()):
            break
        time.sleep(0.1)
    assert all(j["status"] == "completed" for j in client.get("/api/jobs").json())

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    srv = uvicorn.Server(uvicorn.Config(server.app, host="127.0.0.1", port=port, log_level="warning"))
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}", server
    srv.should_exit = True
    t.join(10)
    for k, v in saved.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v


@pytest.fixture(scope="module")
def browser() -> Iterator[Any]:
    p = pw.sync_playwright().start()
    wanted = os.environ.get("AAPCONV_E2E_CHANNEL")
    channels = [wanted] if wanted else ["msedge", "chrome", "chromium"]
    b, errors = None, []
    for ch in channels:
        try:
            b = p.chromium.launch(channel=None if ch == "chromium" else ch)
            break
        except Exception as exc:  # noqa: BLE001 - try the next browser
            errors.append(f"{ch}: {str(exc).splitlines()[0]}")
    if b is None:
        p.stop()
        pytest.skip("no browser for Playwright: " + "; ".join(errors))
    yield b
    b.close()
    p.stop()


@pytest.fixture
def page(browser: Any, live: tuple[str, Any]) -> Iterator[Any]:
    ctx = browser.new_context(viewport={"width": 1440, "height": 640}, base_url=live[0])
    pg = ctx.new_page()
    errors: list[str] = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    yield pg
    ctx.close()
    assert not errors, f"JavaScript errors: {errors}"


def _rows(page: Any) -> list[str]:
    page.wait_for_selector("#convTable tbody tr[data-id]")
    return page.eval_on_selector_all("#convTable tbody tr[data-id]", "rs => rs.map(r => r.dataset.id)")


def _focus_in(page: Any, sel: str) -> bool:
    return bool(page.evaluate(f"document.querySelector('{sel}').contains(document.activeElement)"))


def _drawer_open(page: Any, name: str = "file") -> bool:
    return bool(page.evaluate(f"!document.getElementById('drawer-{name}').hidden"))


def _params(page: Any) -> dict[str, str]:
    return dict(page.evaluate("[...new URLSearchParams(location.search)]"))


# ---------------------------------------------------------------- shell and Conversions
def test_conversions_is_the_full_width_home_page(page: Any) -> None:
    page.goto("/")
    ids = _rows(page)
    assert len(ids) == 14  # two runs of the sample repository, 7 files each
    assert page.get_attribute('.nav a[href="/"]', "aria-current") == "page"
    nav = page.locator(".nav").bounding_box()
    table = page.locator("#convTable").bounding_box()
    assert table["width"] >= 1440 - nav["width"] - 60, "the table uses the full width next to the slim navigation"
    kpis = page.eval_on_selector_all("#convSummary .kpi .l", "e => e.map(x => x.textContent)")
    assert kpis == ["Repos", "Repo + branch", "Files scanned", "Certified", "Review", "Not converted"]
    headers = page.eval_on_selector_all(
        "#convTable thead th", "e => e.map(x => x.textContent.replace(/[▲▼↕]/g, '').trim())"
    )
    assert headers == ["Repo", "Branch", "File path", "Status", "Rules applied", "Findings", "Last run"]


def test_filters_sort_and_scroll_live_in_the_url(page: Any) -> None:
    page.goto("/")
    _rows(page)
    page.select_option("#f_lob", "Payments")
    page.wait_for_function("document.querySelectorAll('#convTable tbody tr').length === 7")
    page.click('#convTable th button[data-sort="findings"]')
    page.wait_for_function("new URLSearchParams(location.search).get('sort') === 'findings'")
    assert _params(page)["lob"] == "Payments" and _params(page)["dir"] == "desc"
    page.evaluate("document.getElementById('main').scrollTop = 60")
    page.wait_for_function("new URLSearchParams(location.search).get('y') === '60'")
    first = _rows(page)[0]
    page.reload()
    _rows(page)
    assert page.input_value("#f_lob") == "Payments" and _rows(page)[0] == first
    page.wait_for_function("document.getElementById('main').scrollTop === 60")
    page.goto("/coverage")
    page.go_back()
    page.wait_for_function("document.querySelectorAll('#convTable tbody tr').length === 7")
    assert page.input_value("#f_lob") == "Payments"


def test_drawer_opens_from_a_row_keeps_table_state_and_closes_with_esc(page: Any) -> None:
    page.goto("/?q=yml")
    ids = _rows(page)
    page.evaluate("document.getElementById('main').scrollTop = 40")
    page.wait_for_function("new URLSearchParams(location.search).get('y') === '40'")
    target = ids[1]
    page.click(f'#convTable tr[data-id="{target}"] td.path')
    page.wait_for_selector("#drawer-file.open")
    assert page.get_attribute("#drawer-file", "role") == "dialog"
    assert page.get_attribute("#drawer-file", "aria-modal") == "true"
    assert _params(page)["file"] == target and _params(page)["q"] == "yml"
    assert _focus_in(page, "#drawer-file"), "focus moves into the drawer"
    width = page.locator("#drawer-file").bounding_box()["width"]
    assert abs(width - 720) <= 2, "default width is 50% of the viewport"
    # the table stays visible behind it with its filters, rows and scroll position
    assert page.locator("#convTable").is_visible() and _rows(page) == ids
    assert page.input_value("#f_q") == "yml"
    assert page.evaluate("document.getElementById('main').scrollTop") == 40
    page.wait_for_selector("#drawer-file .sbs .code")  # side-by-side diff
    assert page.locator("#drawer-file .rule-badge").count() > 0, "changed blocks carry rule badges"
    page.keyboard.press("Escape")
    page.wait_for_function("document.getElementById('drawer-file').hidden")
    assert "file" not in _params(page) and _params(page)["q"] == "yml"
    assert page.evaluate("document.activeElement.dataset.id") == target, "focus returns to the row"
    assert page.evaluate("document.getElementById('main').scrollTop") == 40


def test_drawer_closes_with_browser_back_and_link_is_shareable(page: Any) -> None:
    page.goto("/?status=CERTIFIED")
    ids = _rows(page)
    page.click(f'#convTable tr[data-id="{ids[0]}"] td.path')
    page.wait_for_selector("#drawer-file.open")
    url = page.url
    page.go_back()
    page.wait_for_function("document.getElementById('drawer-file').hidden")
    assert _params(page) == {"status": "CERTIFIED"} and len(_rows(page)) == len(ids)
    page.go_forward()
    page.wait_for_selector("#drawer-file.open")
    page.goto(url)  # a shared link opens the same file
    page.wait_for_selector("#drawer-file.open")
    assert page.locator("#drawer-file .drawer-title").inner_text() == ids[0].split(":", 1)[1]
    page.click('#drawer-file [data-act="close"]')
    page.wait_for_function("document.getElementById('drawer-file').hidden")
    assert "file" not in _params(page)


def test_prev_next_move_through_the_rows(page: Any) -> None:
    page.goto("/")
    ids = _rows(page)
    title = lambda: page.locator("#drawer-file .drawer-title").inner_text()  # noqa: E731
    page.click(f'#convTable tr[data-id="{ids[0]}"] td.path')
    page.wait_for_selector("#drawer-file.open")
    assert page.is_disabled('#drawer-file [data-act="prev"]')
    page.click('#drawer-file [data-act="next"]')
    page.wait_for_function(f"new URLSearchParams(location.search).get('file') === {json.dumps(ids[1])}")
    assert title() == ids[1].split(":", 1)[1] and _drawer_open(page)
    assert page.get_attribute(f'#convTable tr[data-id="{ids[1]}"]', "class") == "sel"
    page.keyboard.press("j")  # keyboard shortcut for next
    page.wait_for_function(f"new URLSearchParams(location.search).get('file') === {json.dumps(ids[2])}")
    page.click('#drawer-file [data-act="prev"]')
    page.wait_for_function(f"new URLSearchParams(location.search).get('file') === {json.dumps(ids[1])}")
    page.go_back()  # prev/next replace the history entry, so one Back closes the drawer
    page.wait_for_function("document.getElementById('drawer-file').hidden")
    assert "file" not in _params(page)


def test_drawer_traps_focus_and_tabs_work(page: Any) -> None:
    page.goto("/")
    ids = _rows(page)
    page.click(f'#convTable tr[data-id="{ids[2]}"] td.path')
    page.wait_for_selector("#drawer-file.open")
    for _ in range(30):
        page.keyboard.press("Tab")
        assert _focus_in(page, "#drawer-file")
    for _ in range(5):
        page.keyboard.press("Shift+Tab")
        assert _focus_in(page, "#drawer-file")
    for tab, text in (("findings", ""), ("checks", "Equivalence"), ("certificate", "Certificate JSON")):
        page.click(f'#drawer-file [role=tab][data-tab="{tab}"]')
        assert page.get_attribute(f'#drawer-file [data-tab="{tab}"]', "aria-selected") == "true"
        assert _params(page)["tab"] == tab
        if text:
            page.wait_for_selector(f"#drawer-file .drawer-body :text('{text}')")


def test_finding_scrolls_the_diff_to_its_line(page: Any) -> None:
    page.goto("/?status=REVIEW")
    ids = _rows(page)
    page.click(f'#convTable tr[data-id="{ids[0]}"] td.path')
    page.click('#drawer-file [role=tab][data-tab="findings"]')
    row = page.locator("#drawer-file tr[data-line]").first
    line = row.get_attribute("data-line")
    row.click()
    page.wait_for_selector(f'#drawer-file .code [data-old="{line}"].flash')
    assert page.get_attribute('#drawer-file [data-tab="diff"]', "aria-selected") == "true"


def test_drawer_resizes_between_35_and_70_percent_and_is_full_screen_below_1024(page: Any) -> None:
    page.goto("/")
    ids = _rows(page)
    page.click(f'#convTable tr[data-id="{ids[0]}"] td.path')
    page.wait_for_selector("#drawer-file.open")
    # geometry is read once the slide-in transition has settled (it can lag on a loaded machine)
    rect = "(() => { const r = document.getElementById('drawer-file').getBoundingClientRect(); return r; })()"
    page.focus("#drawer-file .drawer-resize")
    for _ in range(30):
        page.keyboard.press("ArrowLeft")
    page.wait_for_function(f"Math.abs({rect}.width - {1440 * 0.70}) <= 2", timeout=5000)
    for _ in range(40):
        page.keyboard.press("ArrowRight")
    page.wait_for_function(f"Math.abs({rect}.width - {1440 * 0.35}) <= 2", timeout=5000)
    page.evaluate("Conv.drawer.setWidth(50)")
    page.set_viewport_size({"width": 900, "height": 700})
    page.wait_for_function(f"(r => r.x === 0 && r.y === 0 && r.width === 900)({rect})", timeout=5000)


def test_global_search(page: Any) -> None:
    page.goto("/coverage")
    page.fill("#gsearch", "R5")
    page.keyboard.press("Enter")
    page.wait_for_function("location.pathname === '/' && new URLSearchParams(location.search).get('rule') === 'R5'")
    assert {i.split(":", 1)[1] for i in _rows(page)} == {"collections/requirements.yml"}


# ---------------------------------------------------------------- Coverage
def _tab_labels(page: Any) -> list[str]:
    page.wait_for_selector("#covTabs [role=tab]")
    return page.eval_on_selector_all("#covTabs [role=tab]", "e => e.map(x => x.firstChild.textContent)")


def test_coverage_renders_every_guide_in_yaml_order(page: Any) -> None:
    page.goto("/coverage")
    labels = _tab_labels(page)
    assert labels == [g["version"] for g in COVERAGE["guides"]] + ["Other changes"]
    assert page.locator("#covHeader").inner_text().count("%") == 1
    total = 0
    for i, guide in enumerate([*COVERAGE["guides"], None]):
        page.click(f"#covTabs [role=tab] >> nth={i}")
        page.wait_for_function(
            f"document.querySelectorAll('#covTabs [role=tab]')[{i}].getAttribute('aria-selected') === 'true'"
        )
        names = page.eval_on_selector_all("#covBody [data-section]", "e => e.map(x => x.dataset.section)")
        if guide is None:
            assert names == [g["name"] for g in COVERAGE["extra_groups"]]
            assert not page.locator("#covBody .guide-head a.ext").count()
            continue
        assert names == [s["name"] for s in guide["sections"]], f"{guide['version']}: sections in the guide's order"
        assert page.get_attribute("#covBody .guide-head a.ext", "href") == guide["url"]
        assert page.locator("#covBody .guide-head h2").inner_text() == guide["title"]
        for s in guide["sections"]:
            sec = page.locator(f'#covBody [data-section="{s["name"]}"]').first
            has_text = sec.locator(":scope > .no-notable").count() == 1
            assert has_text == bool(s.get("no_notable_changes")), f"{guide['version']} {s['name']}"
        total += page.locator("#covBody .cov-item").count()
    page.click("#covTabs [role=tab] >> nth=7")
    extra = page.locator("#covBody .cov-item").count()
    assert (total, extra) == (74, 12)


def test_coverage_filters_search_and_csv(page: Any) -> None:
    page.goto("/coverage?v=2.16")
    _tab_labels(page)
    assert page.locator("#covBody .cov-item").count() == 13
    page.select_option("#cov_action", "AUTO_FIX")
    page.wait_for_function("new URLSearchParams(location.search).get('action') === 'AUTO_FIX'")
    auto = page.locator("#covBody .cov-item").count()
    assert 0 < auto < 13
    page.fill("#cov_q", "C216-09")
    page.wait_for_function("document.querySelectorAll('#covBody .cov-item').length === 1")
    with page.expect_download() as dl:
        page.click("#cov_csv")
    text = Path(dl.value.path()).read_text(encoding="utf-8-sig")
    lines = text.strip().splitlines()
    assert lines[0] == '"version","section","item id","item text","rule ids","action","tier","status","files found"'
    assert len(lines) == 2 and '"P216-11"' in lines[1] and '"Covered: auto-fix"' in lines[1]
    page.click("#cov_collapse")
    assert page.evaluate("[...document.querySelectorAll('#covBody details')].every(d => !d.open)")
    page.click("#cov_expand")
    assert page.evaluate("[...document.querySelectorAll('#covBody details')].every(d => d.open)")


def test_rule_chip_opens_the_shared_drawer(page: Any) -> None:
    page.goto("/coverage")
    _tab_labels(page)
    chip = page.locator("#covBody .rule-chip[data-rule]").first
    rid = chip.get_attribute("data-rule")
    chip.click()
    page.wait_for_selector("#drawer-rule.open")
    assert page.get_attribute("#drawer-rule", "role") == "dialog"
    assert page.locator("#drawer-rule .drawer-title").inner_text() == rid
    body = page.locator("#drawer-rule .drawer-body").inner_text()
    for label in ("Change", "Detect", "Action", "Tier", "Source", "Scope"):
        assert label in body
    assert _params(page)["rule"] == rid
    page.keyboard.press("Escape")
    page.wait_for_function("document.getElementById('drawer-rule').hidden")
    assert page.evaluate("document.activeElement.dataset.rule") == rid


def test_found_in_opens_conversions_filtered_by_rule(page: Any) -> None:
    page.goto("/coverage?v=other")
    _tab_labels(page)
    link = page.locator("#covBody a.found").first
    link.click()
    page.wait_for_function("location.pathname === '/'")
    rule = _params(page)["rule"]
    assert page.input_value("#f_rule") == rule and len(_rows(page)) >= 1


def test_unknown_rule_ids_show_an_error_banner(page: Any, live: tuple[str, Any], tmp_path: Path) -> None:
    server = live[1]
    from aapconv.rules.coverage import load_state

    raw = json.loads(json.dumps(COVERAGE))
    raw["guides"][1]["sections"][0]["items"][0]["rules"] = ["C211-01", "NOPE-01"]
    raw["extra_groups"][0]["items"][0]["rules"] = ["NOPE-02"]
    bad = tmp_path / "coverage.yaml"
    bad.write_text(yaml.safe_dump(raw), encoding="utf-8")
    good = server.COVERAGE
    server.COVERAGE = load_state(bad, None, "2026-01-01T00:00:00+00:00")
    try:
        page.goto("/coverage")
        page.wait_for_selector("#covError")
        text = page.locator("#covError").inner_text()
        assert "NOPE-01" in text and "NOPE-02" in text and page.get_attribute("#covError", "role") == "alert"
        page.click("#covTabs [role=tab] >> nth=7")
        assert page.locator('#covBody .rule-chip.act-missing[data-rule="NOPE-02"]').count() == 1
    finally:
        server.COVERAGE = good
    page.reload()
    _tab_labels(page)
    assert page.locator("#covError").count() == 0


def test_runs_page_and_job_drawer(page: Any) -> None:
    page.goto("/runs")
    page.wait_for_selector("#runTable tbody tr[data-job]")
    assert page.locator("#runTable tbody tr").count() == 2
    page.click("#runTable tbody tr >> nth=0")
    page.wait_for_selector("#drawer-run.open")
    page.wait_for_selector("#drawer-run :text('Download converted repository (.zip)')")
    page.click("#drawer-run :text('Open files in Conversions')")
    page.wait_for_function("location.pathname === '/' && !!new URLSearchParams(location.search).get('job')")
    assert len(_rows(page)) == 7 and page.locator("#f_jobchip .chip").count() == 1
    page.click('.nav a[href="/runs"]')
    page.click("#runNew")
    page.wait_for_selector("#drawer-run.open #start")
    assert page.is_disabled("#start") and _params(page)["new"] == "1"
    page.keyboard.press("Escape")
    page.wait_for_function("document.getElementById('drawer-run').hidden")


# ---------------------------------------------------------------- Test page: individual files, test mode
PLAY = b"- hosts: all\n  tasks:\n    - name: install\n      yum: name=httpd state=present\n"
TASKS = b"- name: copy\n  ansible.builtin.copy:\n    src: a\n    dest: /tmp/a\n"


def test_test_page_uploads_files_and_reports_pending(page: Any) -> None:
    page.goto("/test")
    page.wait_for_selector("#testTable .empty")
    page.click("#testNew")
    page.wait_for_selector("#drawer-test.open #start")
    assert page.is_disabled("#drawer-test #start")
    page.set_input_files(
        "#drawer-test #file",
        [
            {"name": "web.yml", "mimeType": "text/yaml", "buffer": PLAY},
            {"name": "copy.yml", "mimeType": "text/yaml", "buffer": TASKS},
        ],
    )
    assert "2 files" in page.inner_text("#drawer-test #fname")
    assert page.locator("#drawer-test #upList code").count() == 2
    page.fill("#drawer-test #repoName", "ui-files")
    page.click("#drawer-test #start")
    page.wait_for_selector("#drawer-test :text('Still need conversion')", timeout=60000)
    assert "NEEDS WORK" in page.inner_text("#drawer-test")
    assert "not fully converted" in page.inner_text("#drawer-test")
    assert page.locator("#drawer-test :text('Download converted repository')").count() == 0
    page.wait_for_selector("#testTable tbody tr[data-job]")
    assert page.locator("#testTable tbody tr").count() == 1
    # Runs lists conversions only; the test run does not replace them on Conversions
    page.goto("/runs")
    page.wait_for_selector("#runTable tbody tr[data-job]")
    assert page.locator("#runTable tbody tr").count() == 2


def test_runs_form_rejects_zip_with_files(page: Any) -> None:
    page.goto("/runs?new=1")
    page.wait_for_selector("#drawer-run.open #start")
    page.set_input_files(
        "#drawer-run #file",
        [
            {"name": "a.zip", "mimeType": "application/zip", "buffer": b"PK"},
            {"name": "web.yml", "mimeType": "text/yaml", "buffer": PLAY},
        ],
    )
    assert "not both" in page.inner_text("#drawer-run #startErr")
    assert page.is_disabled("#drawer-run #start")


# ---------------------------------------------------------------- shell: theme details
def test_rules_page_lists_rules_and_conversions_keeps_its_rule_autocomplete(page: Any) -> None:
    # the Rules list and the Conversions rule-ID datalist once shared an id; each must render into its own element
    page.goto("/rules")
    page.wait_for_selector("#page-rules #ruleList .ritem")
    assert page.locator("#page-rules #ruleList .ritem").count() >= 50
    page.goto("/")
    page.wait_for_selector("#convTable tbody tr[data-id]")
    page.wait_for_function("document.querySelectorAll('#f_ruleList option').length > 0")
    assert page.locator("#f_ruleList .ritem").count() == 0


def test_navigation_collapses_and_status_chips(page: Any) -> None:
    page.goto("/")
    page.wait_for_selector("#convTable tbody tr[data-id]")
    page.wait_for_function("document.querySelector('#engineChip b').textContent === 'Ready'")
    wide = page.locator(".nav").bounding_box()["width"]
    page.click("#navToggle")
    assert page.get_attribute("#navToggle", "aria-expanded") == "false"
    assert page.locator(".nav").bounding_box()["width"] < wide / 2
    assert page.get_attribute('.nav a[href="/coverage"]', "title") == "Coverage"
    page.reload()
    page.wait_for_selector("#convTable tbody tr[data-id]")
    assert page.evaluate("document.body.classList.contains('nav-c')"), "the choice is remembered"
    page.click("#navToggle")
    assert not page.evaluate("document.body.classList.contains('nav-c')")


def test_fix_panel_approves_a_suggested_fix_and_offers_a_new_run(page: Any) -> None:
    page.goto("/?status=REVIEW")
    ids = _rows(page)
    opened = False
    for rid in ids:
        page.click(f'#convTable tr[data-id="{rid}"] td.path')
        page.click('#drawer-file [role=tab][data-tab="findings"]')
        try:
            page.wait_for_selector("#drawer-file button:has-text('Fix…')", timeout=3000)
            opened = True
            break
        except pw.TimeoutError:
            continue
    assert opened, "no REVIEW file offers a fix"
    page.click("#drawer-file button:has-text('Fix…')")
    page.wait_for_selector("#drawer-file .fix-panel .fix-opt")
    assert page.locator("#drawer-file .fix-panel .fix-opt").count() >= 2  # a rule-based fix and the hand edit
    assert "rule-based suggestion" in page.inner_text("#drawer-file .fix-panel")
    page.click("#drawer-file .fix-panel button:has-text('Approve this fix')")
    page.wait_for_selector("#drawer-file .fix-panel .note.err")  # no approver yet
    page.fill("#drawer-file .fix-panel input[id^=fxWho]", "Change Board")
    page.click("#drawer-file .fix-panel button:has-text('Approve this fix')")
    page.wait_for_selector("#drawer-file button.fix-ok")
    page.wait_for_selector("#drawer-file button:has-text('Apply approved fixes (new run)')")
    # revoke so the other tests see the original state
    assert "Approved by Change Board" in page.inner_text("#drawer-file .fix-panel")  # panel stays open
    page.click("#drawer-file .fix-panel button:has-text('Revoke')")
    page.wait_for_selector("#drawer-file button:has-text('Fix…')")
